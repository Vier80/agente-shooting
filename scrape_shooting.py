#!/usr/bin/env python3
"""Agente Shooting – risultati ISSF -> Notion (scheda 60)

Versione 0.3.2 (30/11/2026): squadre miste del PDF corrette
  - nome della squadra anche senza numero ("CHINESE TAIPEI", "OMAN");
  - Fin = 0 (coppie non finaliste) NON è una finale;
  - componenti scritti con il solo cognome ("YECHSHENKO,  1201") letti lo stesso;
  - intestazione "Classification: ..." spezzata su due righe: la specialità si prende dalla riga dopo;
    nel rapporto le intestazioni incomplete (per lo skeet donne di Doha).
Versione 0.3.1 (30/11/2026): il campo "solo_gara" accetta anche testo come "solo_gara = 3375"
  (si prende il numero) e, se la gara non c'è nel calendario, lo script lo dice chiaramente.
Versione 0.3 (30/11/2026): lettore del PDF corretto sul Results Book vero di Doha
  - squadre miste scritte "Mix Team - W/M" (prima si cercava solo "Mixed");
  - nome attaccato al pettorale ("Farrukh1175") e pettorale con la R davanti ("R1102");
  - nel rapporto: righe lette per classifica e righe con TRAP/SKEET che non sono intestazioni.
Versione 0.2 (27/11/2026, sessione 2)
-------------------------------------
Legge dal sito ufficiale ISSF (https://www.issf-sports.org) i risultati delle gare SENIOR
di tiro a segno (carabina, pistola) e tiro a volo (trap, skeet) dal 1/1/2026 e li scrive
nel database Notion "🎯 Agente Shooting", UNA RIGA PER TIRATORE E PER FASE
(Qualificazione, Finale). Squadre miste: una riga per coppia, con i due componenti
nei campi "Membri" e "ID ISSF membri". DNS/DSQ: riga scritta con la nota, senza posizione.

Gare lette (decisioni di Gualtiero del 27/11/2026):
  Coppe del Mondo, Finale di Coppa del Mondo, Campionati del Mondo,
  Campionati continentali, Giochi continentali. Grand Prix ESCLUSI.
Specialità: solo le olimpiche senior (elenco EVENTI).

Come funziona il sito (scheda 60 §3)
  1. Elenco gare: /calendar e /competitions (solo l'anno in corso) + gare_extra.txt.
  2. Indice gara: /competitions/<id>/results -> link con un codice esadecimale,
     es. ";;0;ARM;1;F;I;1;0;0" = specialità ARM, genere 1 (uomini), fase F, tipo I.
  3. Pagina fase: tabella HTML con posizione, nome, NOC, ID ISSF, punteggio, note.
  4. Gare con i risultati SOLO nel PDF "Results Book" (elenco in gare_pdf.txt, oggi i
     Campionati asiatici di tiro a volo di Doha): il PDF viene letto con pdfplumber.
     Nel PDF non c'è l'ID ISSF: le righe hanno "ID ISSF" vuoto e la nota "da PDF".

Variabili (Secrets del repository): NOTION_TOKEN, NOTION_DATABASE_ID.
DRY_RUN=true (predefinito) = solo prova: legge Notion se può, NON scrive, e salva
prova_shooting.csv e rapporto_shooting.txt.

Uso
---
  DRY_RUN=true  python scrape_shooting.py                 prova
  DRY_RUN=false python scrape_shooting.py                 scrittura su Notion
  python scrape_shooting.py --solo-gara 3280              una sola gara
  python scrape_shooting.py --da-file pagina.html         analizza una pagina salvata (collaudo)
  python scrape_shooting.py --da-pdf libro.pdf --gara 3375  analizza un PDF salvato (collaudo)
"""
import argparse
import csv
import io
import os
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

CARTELLA = Path(__file__).resolve().parent
AVVIO = time.monotonic()

# ====================================================================== IMPOSTAZIONI
SITO = "https://www.issf-sports.org"
DATA_INIZIO = "2026-01-01"           # gare che iniziano da questa data in poi
PAUSA = 1.0                          # secondi tra una richiesta e l'altra al sito ISSF
PAUSA_NOTION = 0.35                  # secondi tra una scrittura e l'altra su Notion
# Nota: ogni lancio rilegge TUTTE le pagine (circa 300, 5-6 minuti) e scrive solo le righe con un
# "ID univoco" nuovo. Così una fase interrotta a metà si completa al lancio successivo.
TEMPO_MAX_MINUTI = float(os.getenv("TEMPO_MAX_MINUTI", "").strip() or 110)

NOTION_TOKEN = os.getenv("NOTION_TOKEN", "").strip()
_grezzo = os.getenv("NOTION_DATABASE_ID", "").strip().replace("-", "")
_trovato = re.search(r"[0-9a-fA-F]{32}", _grezzo)
DATABASE_ID = _trovato.group(0) if _trovato else _grezzo
DRY_RUN = os.getenv("DRY_RUN", "true").strip().lower() != "false"

INTESTAZIONI = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/pdf",
    "Accept-Language": "en",
}
NOTION_HEADERS = {
    "Authorization": f"Bearer {NOTION_TOKEN}",
    "Notion-Version": "2022-06-28",            # stessa versione dell'agente scherma
    "Content-Type": "application/json",
}

# Livelli di gara, riconosciuti dal TITOLO (il sito non ha un campo "livello").
# La prima regola che corrisponde vince. None = gara esclusa.
LIVELLI = [
    (r"junior|youth|course|academy|assembly|target sprint|moving target|300m", None),
    (r"world cup final", "Finale di Coppa del Mondo"),
    (r"world cup", "Coppa del Mondo"),
    (r"world championship", "Campionati del Mondo"),
    (r"(european|asian|african|oceania\w*) championship|championship of the americas",
     "Campionati continentali"),
    (r"asian games|pan american games|european games|african games|pacific games",
     "Giochi continentali"),
    (r"grand prix", "Grand Prix"),
]
# Decisione del 27/11/2026: Grand Prix esclusi, tutto il resto incluso
LIVELLI_AMMESSI = {"Coppa del Mondo", "Finale di Coppa del Mondo", "Campionati del Mondo",
                   "Campionati continentali", "Giochi continentali"}

# Specialità olimpiche: codice ISSF -> (Disciplina in Notion, Gruppo)
EVENTI = {
    "ARM": ("Carabina 10m", "Tiro a segno"), "ARW": ("Carabina 10m", "Tiro a segno"),
    "R3PM": ("Carabina 50m 3 posizioni", "Tiro a segno"), "R3PW": ("Carabina 50m 3 posizioni", "Tiro a segno"),
    "APM": ("Pistola 10m", "Tiro a segno"), "APW": ("Pistola 10m", "Tiro a segno"),
    "RFPM": ("Pistola 25m automatica", "Tiro a segno"), "SPW": ("Pistola 25m", "Tiro a segno"),
    "ARMT": ("Carabina 10m squadra mista", "Tiro a segno"),
    "APMT": ("Pistola 10m squadra mista", "Tiro a segno"),
    "TRM": ("Trap", "Tiro a volo"), "TRW": ("Trap", "Tiro a volo"),
    "SKM": ("Skeet", "Tiro a volo"), "SKW": ("Skeet", "Tiro a volo"),
    "SKMT": ("Skeet squadra mista", "Tiro a volo"),
    "TRMT": ("Trap squadra mista", "Tiro a volo"),     # [DA VERIFICARE] se è nel programma LA28
}
GENERI = {"0": "Women", "1": "Men", "2": "Mixed"}       # 3 e 4 = junior: scartati
FASI = {"Q": "Qualificazione", "F": "Finale"}            # E (Elimination Relay), K (Medal Matches): esclusi

# Nomi ESATTI delle colonne del db "🎯 Agente Shooting" (creato il 27/11/2026, scheda 60 §6)
COLONNE = {
    "titolo": "Risultato", "nome": "Nome", "noc": "NOC", "id_issf": "ID ISSF", "membri": "Membri",
    "id_membri": "ID ISSF membri", "gruppo": "Gruppo", "disciplina": "Disciplina", "gender": "Gender",
    "fase": "Fase", "livello": "Livello", "torneo": "Torneo", "pos": "Pos", "punteggio": "Punteggio",
    "note": "Note", "data": "Data", "fonte": "Fonte", "uid": "ID univoco",
}

MESI = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

_righe_log = []


def log(testo=""):
    """Stampa a video e conserva la riga per rapporto_shooting.txt."""
    print(testo, flush=True)
    _righe_log.append(str(testo))


def minuti():
    return (time.monotonic() - AVVIO) / 60


# ====================================================================== SITO ISSF
_sessione = requests.Session()
_sessione.headers.update(INTESTAZIONI)


def scarica(percorso, binario=False):
    """Scarica una pagina (o un PDF) del sito ISSF; riprova 3 volte. None se 404."""
    url = percorso if percorso.startswith("http") else SITO + percorso
    for tentativo in range(3):
        try:
            r = _sessione.get(url, timeout=90 if binario else 40)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content if binario else r.text
        except requests.RequestException:
            if tentativo == 2:
                raise
            time.sleep(3 + 3 * tentativo)
        finally:
            time.sleep(PAUSA)


def decodifica(codice_hex):
    """'3b3b303b41524d...' -> ';;0;ARM;1;F;I;1;0;0' -> specialità, genere, fase, tipo."""
    try:
        testo = bytes.fromhex(codice_hex).decode("ascii")
    except ValueError:
        return None
    parti = testo.split(";")
    if len(parti) < 7:
        return None
    return {"testo": testo, "evento": parti[3], "genere": parti[4], "fase": parti[5], "tipo": parti[6],
            "parte": parti[8] if len(parti) > 8 else "0"}


def date_gara(testo):
    """'11  - 22 Jan 2026' / '27 Feb - 05 Mar 2026' -> ('2026-01-11', '2026-01-22')."""
    m = re.search(r"(\d{1,2})\s*([A-Za-z]{3})?\s*(\d{4})?\s*-\s*(\d{1,2})\s*([A-Za-z]{3})\s*(\d{4})", testo)
    if not m:
        return None, None
    g1, m1, a1, g2, m2, a2 = m.groups()
    fine = date(int(a2), MESI[m2.lower()], int(g2))
    inizio = date(int(a1 or a2), MESI[(m1 or m2).lower()], int(g1))
    if inizio > fine:                                   # es. "28 Dec - 03 Jan 2027"
        inizio = inizio.replace(year=inizio.year - 1)
    return inizio.isoformat(), fine.isoformat()


def livello(titolo):
    t = titolo.lower()
    for regola, nome in LIVELLI:
        if re.search(regola, t):
            return nome
    return None


def leggi_elenco(nome_file):
    """Numeri di gara da un file di testo (uno per riga; dopo # è commento)."""
    percorso = CARTELLA / nome_file
    if not percorso.exists():
        return []
    out = []
    for riga in percorso.read_text(encoding="utf-8").splitlines():
        riga = riga.split("#")[0].strip()
        if riga.isdigit():
            out.append(riga)
    return out


def elenco_gare():
    """Gare dell'anno in corso lette da /calendar e /competitions, più quelle di gare_extra.txt."""
    gare = {}
    for pagina in ("/calendar", "/competitions"):
        soup = BeautifulSoup(scarica(pagina) or "", "html.parser")
        for a in soup.select('a[href^="/competitions/"]'):
            m = re.fullmatch(r"/competitions/(\d+)", a.get("href", ""))
            if not m:
                continue
            blocchi = [d.get_text(" ", strip=True) for d in a.find_all("div") if not d.find("div")]
            blocchi += [s.get_text(" ", strip=True) for s in a.find_all(["p", "span"])]
            inizio, fine = date_gara(" | ".join(b for b in blocchi if b))
            if not inizio:
                continue
            # titolo = il blocco senza anno e senza virgola; luogo = il blocco con la virgola ("Doha, Qatar")
            titolo = next((b for b in blocchi if b and not re.search(r"\d{4}", b) and "," not in b), "")
            luogo = next((b for b in blocchi if "," in b), "")
            gare.setdefault(m.group(1), {"id": m.group(1), "titolo": titolo, "luogo": luogo,
                                         "inizio": inizio, "fine": fine})
    for numero in leggi_elenco("gare_extra.txt"):
        gare.setdefault(numero, {"id": numero, "titolo": "", "luogo": "", "inizio": "", "fine": "",
                                 "extra": True})
    return list(gare.values())


def info_gara_da_pagina(gara):
    """Per le gare di gare_extra.txt: titolo, luogo e date letti dalla pagina della gara."""
    soup = BeautifulSoup(scarica(f"/competitions/{gara['id']}") or "", "html.parser")
    testo = soup.get_text(" | ", strip=True)
    gara["inizio"], gara["fine"] = date_gara(testo)
    titolo = soup.find(["h1", "h2"])
    gara["titolo"] = titolo.get_text(" ", strip=True) if titolo else ""
    return gara


def fasi_della_gara(id_gara):
    """Link alle pagine dei risultati di una gara (codice decodificato) e link al Results Book PDF."""
    html = scarica(f"/competitions/{id_gara}/results") or ""
    fasi, visti = [], set()
    for m in re.finditer(rf'href="/competitions/{id_gara}/results/([0-9a-f]+)"', html):
        if m.group(1) in visti:
            continue
        visti.add(m.group(1))
        c = decodifica(m.group(1))
        if c:
            c["url"] = f"{SITO}/competitions/{id_gara}/results/{m.group(1)}"
            fasi.append(c)
    libro = re.search(r'href="(https://backoffice[^"]+completeresult[^"]+\.pdf)"', html)
    return fasi, (libro.group(1) if libro else "")


def fase_utile(c):
    """True se la pagina è di una specialità olimpica senior, fase Q o F, classifica individuale
    (o delle coppie per le squadre miste). Scarta junior, start list (S), classifiche per nazioni (T)."""
    if c["evento"] not in EVENTI or c["genere"] not in GENERI or c["fase"] not in FASI:
        return False
    if c["evento"].endswith("MT"):
        return c["tipo"] == "T"
    return c["tipo"] == "I"


# ====================================================================== PAGINA RISULTATI (HTML)
NUMERO = re.compile(r"^\d+(\.\d+)?$")


def pulisci(testo):
    return re.sub(r"\s+", " ", (testo or "").replace("\xa0", " ")).strip()


def leggi_pagina_risultati(html):
    """Trasforma una pagina risultati ISSF in (intestazione, righe).

    righe: pos, nome, noc, id_issf, punteggio, note, membri, id_membri
      - individuali: una riga per tiratore (anche DNS/DSQ, senza posizione);
      - squadre miste: una riga per coppia, membri e id_membri separati da " / ".
    """
    soup = BeautifulSoup(html, "html.parser")
    titoli = [pulisci(h.get_text()) for h in soup.find_all(["h2", "h3"])]
    inizio = titoli.index("Results") if "Results" in titoli else -1
    specialita = titoli[inizio + 1] if 0 <= inizio < len(titoli) - 1 else ""
    fase = titoli[inizio + 2] if 0 <= inizio < len(titoli) - 2 else ""
    data_txt = pulisci((soup.select_one("p.font-semibold") or soup.new_tag("p")).get_text())
    m = re.match(r"(\d{1,2}) ([A-Za-z]{3}) (\d{4})", data_txt)
    data_fase = date(int(m.group(3)), MESI[m.group(2).lower()], int(m.group(1))).isoformat() if m else ""

    tabella = soup.select_one("table.result_xml_resulttable")
    righe = []
    if tabella is None:
        return {"specialita": specialita, "fase": fase, "data": data_fase}, righe

    for tr in tabella.find_all("tr"):
        classi = tr.get("class") or []
        if "result_xml_resulttable_heading" in classi or "result_xml_resulttable_seriesitem" in classi \
                or "sh_bottom" in classi:
            continue                                    # intestazioni e righe dei piattelli
        celle = tr.find_all("td", recursive=False)
        if len(celle) < 4 or celle[0].get("colspan"):
            continue                                    # righe vuote o dei singoli colpi
        testi = [pulisci(c.get_text()) for c in celle]
        link = tr.select_one('a[href^="/athletes/"]')
        pos = testi[0] if testi[0].isdigit() else ""

        if link:                                        # riga di un tiratore
            i_nome = next(i for i, c in enumerate(celle) if c.select_one('a[href^="/athletes/"]'))
            nome = pulisci(link.get_text())
            id_issf = link["href"].rstrip("/").split("/")[-1]
            noc = testi[i_nome + 1] if i_nome + 1 < len(testi) else ""
            if not pos and not noc and righe and righe[-1].get("squadra"):
                righe[-1]["membri"].append(nome)        # componente della squadra mista sopra
                righe[-1]["id_membri"].append(id_issf)
                continue
        else:                                           # riga di una squadra (nome senza link)
            i_nome = next((i for i, t in enumerate(testi[1:], 1) if t and not NUMERO.match(t)), None)
            if i_nome is None or i_nome + 1 >= len(testi):
                continue
            nome, id_issf, noc = testi[i_nome], "", testi[i_nome + 1]
            if not re.fullmatch(r"[A-Z]{3}", noc):
                continue
        dopo = testi[i_nome + 2:]
        numeri = [t for t in dopo if NUMERO.match(t)]
        note = [t for t in dopo if t and not NUMERO.match(t)]
        righe.append({"pos": pos, "nome": nome, "noc": noc, "id_issf": id_issf,
                      "punteggio": numeri[-1] if numeri else "", "note": " ".join(note),
                      "squadra": not link, "membri": [], "id_membri": []})
    for r in righe:
        r["membri"] = " / ".join(r["membri"])
        r["id_membri"] = " / ".join(r["id_membri"])
    return {"specialita": specialita, "fase": fase, "data": data_fase}, righe


# ====================================================================== RESULTS BOOK (PDF)
# Formato visto nel PDF di Doha (scheda 60 §3.5), una classifica per specialità:
#   "Classification: Men - TRAP   Page 1 of 2"
#   "Pos. Name Bib NOC R1 R2 R3 R4 R5 Qua Fin Remarks"
#   "1 NADEEM, Muhammad Farrukh 1175 PAK 23 25 24 24 23 119 27 NFWR - NFAsR"
#   squadra mista: "1 QATAR 2 QAT 45 42 43 130 30 NFWRT NFAsRT"
# Visto nel PDF vero (lancio del 30/11/2026): intestazioni "Men - SKEET", "Men Junior - TRAP",
# "Skeet Team - M", "Mix Team - W/M", "Asc Grand Prix 2026" (gara a parte, ignorata);
# righe con il nome attaccato al pettorale ("NADEEM, Muhammad Farrukh1175 PAK ...") o con il
# pettorale "R1102". Il rapporto stampa intestazioni, righe lette per classifica e righe non
# riconosciute, per correggere il lettore.
RE_CLASSIFICA = re.compile(r"Classification:\s*(.+?)\s*-\s*(TRAP|SKEET)\b", re.I)
RE_COLONNE = re.compile(r"^Pos\.?\s+Name\b(.*)$", re.I)
RE_TIRATORE = re.compile(r"^(\d+)?\s*([^\d,]+?),\s*([^\d]+?)\s*R?(\d{3,5})\s+([A-Z]{3})\s+([\d\s]*\d)?\s*(.*)$")
RE_SQUADRA = re.compile(r"^(\d+)\s+([A-Z][A-Z .'\-]*?(?:\s\d)?)\s+([A-Z]{3})\s+([\d\s]*\d)\s*(.*)$")
RE_MEMBRO = re.compile(r"^([^\d,]+?),\s*([^\d]*?)\s*R?(\d{3,5})\b")


def specialita_pdf(categoria, arma):
    """'Men' + 'TRAP' -> ('TRM', '1'); 'Mixed Team' + 'SKEET' -> ('SKMT', '2'); junior e squadre -> None."""
    c = categoria.lower()
    if "junior" in c or "grand prix" in c:
        return None                                     # junior e "Asc Grand Prix" (gara a parte): esclusi
    base = "TR" if arma.upper() == "TRAP" else "SK"
    if "mix" in c:                                      # "Mix Team - W/M" (PDF di Doha) o "Mixed Team"
        return base + "MT", "2"
    if "team" in c:
        return None                                     # classifica per nazioni: esclusa
    if c.startswith("women"):
        return base + "W", "0"
    if c.startswith("men"):
        return base + "M", "1"
    return None


def leggi_pdf(contenuto):
    """Legge il Results Book PDF e restituisce (blocchi, diagnosi).

    blocchi: {(evento, genere): [righe]}; ogni riga ha pos (classifica finale), nome, noc,
    serie, qua, fin, note, membri, squadra.
    diagnosi: intestazioni trovate e righe non riconosciute (per il rapporto).
    """
    import pdfplumber                                   # installato dal workflow (requirements.txt)
    blocchi, diagnosi = {}, {"intestazioni": [], "non_lette": [], "sospette": [], "incomplete": []}
    attuale, n_serie = None, 5
    sospesa, attesa = None, 0          # intestazione senza TRAP/SKEET: la specialità può essere nella riga dopo
    with pdfplumber.open(io.BytesIO(contenuto)) as pdf:
        for pagina in pdf.pages:
            for riga in (pagina.extract_text() or "").splitlines():
                riga = pulisci(riga)
                m = RE_CLASSIFICA.search(riga)
                if not m and sospesa and attesa > 0:
                    # intestazione spezzata: "Classification: Women -" e, nella riga dopo, "SKEET"
                    a = re.search(r"\b(TRAP|SKEET)\b", riga)
                    attesa -= 1
                    if a and len(riga) < 40:
                        m = re.match(r"(.+?)\s*-?\s*$", sospesa)
                        riga_finta = f"Classification: {m.group(1)} - {a.group(1)}"
                        m = RE_CLASSIFICA.search(riga_finta)
                        sospesa = None
                if not m and "Classification" in riga and not RE_CLASSIFICA.search(riga):
                    t = re.search(r"Classification:?\s*(.*)$", riga).group(1)
                    sospesa, attesa = (t or "?"), 2
                    if riga not in diagnosi["incomplete"]:
                        diagnosi["incomplete"].append(riga)
                    continue
                if m:
                    voce = f"{m.group(1)} - {m.group(2).upper()}"
                    if voce not in diagnosi["intestazioni"]:
                        diagnosi["intestazioni"].append(voce)
                    attuale = specialita_pdf(m.group(1), m.group(2))
                    if attuale:
                        blocchi.setdefault(attuale, [])
                    continue
                m = RE_COLONNE.match(riga)
                if m:
                    n_serie = len(re.findall(r"\bR\d+\b", m.group(1))) or n_serie
                    continue
                if re.search(r"\b(TRAP|SKEET)\b", riga) and len(diagnosi["sospette"]) < 15:
                    diagnosi["sospette"].append(riga)          # TRAP/SKEET fuori da un'intestazione
                if not attuale:
                    continue
                righe = blocchi[attuale]
                squadra = attuale[0].endswith("MT")
                ms = RE_SQUADRA.match(riga) if squadra else None
                if ms:
                    numeri = ms.group(4).split()
                    righe.append({"pos": ms.group(1), "nome": ms.group(2).title(), "noc": ms.group(3),
                                  "serie": numeri[:n_serie], "resto": numeri[n_serie:],
                                  "note": ms.group(5), "squadra": True, "membri": []})
                    continue
                mt = RE_TIRATORE.match(riga)
                if mt and not (squadra and righe and not mt.group(1)):
                    numeri = (mt.group(6) or "").split()
                    righe.append({"pos": mt.group(1) or "", "nome": f"{mt.group(2).strip()} {mt.group(3).strip()}",
                                  "noc": mt.group(5), "serie": numeri[:n_serie], "resto": numeri[n_serie:],
                                  "note": mt.group(7), "squadra": False, "membri": []})
                    continue
                mm = RE_MEMBRO.match(riga)
                if squadra and mm and righe:
                    righe[-1]["membri"].append(pulisci(f"{mm.group(1)} {mm.group(2)}"))   # anche con il solo cognome
                    continue
                if re.match(r"^\d+\s", riga) and len(diagnosi["non_lette"]) < 30:
                    diagnosi["non_lette"].append(riga)
    return blocchi, diagnosi


def righe_da_pdf(blocchi):
    """Dai blocchi del PDF alle righe nel formato delle pagine HTML, divise per fase.

    - Qualificazione: tutti i tiratori, Punteggio = Qua; posizione ricalcolata ordinando per Qua
      (a parità vale l'ordine della classifica) [DA VERIFICARE: spareggi non visibili nel PDF];
    - Finale: solo chi ha il punteggio di finale (Fin); Pos = posizione della classifica finale.
    """
    uscita = {}
    for (evento, genere), righe in blocchi.items():
        qual, fin = [], []
        for r in righe:
            qua = r["resto"][0] if r["resto"] else ""
            fn = r["resto"][1] if len(r["resto"]) > 1 else ""
            if fn and float(fn) == 0:
                fn = ""                                 # Fin = 0: coppia (o tiratore) non finalista
            base = {"nome": r["nome"], "noc": r["noc"], "id_issf": "", "squadra": r["squadra"],
                    "membri": " / ".join(r["membri"]), "id_membri": "",
                    "note": pulisci(("da PDF " + r["note"]).strip())}
            qual.append(dict(base, punteggio=qua, pos_classifica=r["pos"]))
            if fn:
                fin.append(dict(base, punteggio=fn, pos=r["pos"]))
        con_totale = sorted([q for q in qual if q["punteggio"]],
                            key=lambda q: (-float(q["punteggio"]), int(q["pos_classifica"] or 999)))
        for i, q in enumerate(con_totale, 1):
            q["pos"] = str(i)
        for q in qual:
            q.setdefault("pos", "")
        uscita[(evento, genere, "Q")] = qual
        uscita[(evento, genere, "F")] = fin
    return uscita


# ====================================================================== NOTION
def notion(metodo, percorso, **kwargs):
    """Chiamata all'API di Notion; riprova se Notion è occupato (429) o in errore (5xx)."""
    r = None
    for tentativo in range(5):
        r = requests.request(metodo, "https://api.notion.com/v1" + percorso,
                             headers=NOTION_HEADERS, timeout=60, **kwargs)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(float(r.headers.get("Retry-After", 2)) + tentativo)
            continue
        break
    if r.status_code == 404:
        raise RuntimeError("Notion non trova il database: aprilo, ••• → Connessioni, "
                           "aggiungi la connessione «Agente Squash».")
    if not r.ok:
        raise RuntimeError(f"Notion ha risposto {r.status_code}: {r.text[:400]}")
    return r.json()


def controlla_colonne():
    """Si ferma se nel database manca una colonna con il nome esatto della scheda 60."""
    props = notion("GET", f"/databases/{DATABASE_ID}")["properties"]
    mancanti = [c for c in COLONNE.values() if c not in props]
    if mancanti:
        sys.exit("ERRORE: nel database non trovo le colonne: " + ", ".join(mancanti)
                 + ". Colonne presenti: " + ", ".join(props))
    return {nome: p["type"] for nome, p in props.items()}


LIMITE_NOTION = 10000   # una ricerca dell'API Notion restituisce al massimo 10.000 righe (regola 11 del README)


def id_gia_presenti():
    """Tutti gli 'ID univoco' già in Notion.

    Per il limite delle 10.000 righe la lettura è divisa per Disciplina (11 ricerche, ognuna
    ben sotto il limite). Se una arrivasse al limite, lo script si ferma invece di creare doppioni.
    """
    ids = set()
    for disciplina in sorted({d for d, _ in EVENTI.values()}):
        n, cursore = 0, None
        while True:
            corpo = {"page_size": 100,
                     "filter": {"property": COLONNE["disciplina"], "select": {"equals": disciplina}}}
            if cursore:
                corpo["start_cursor"] = cursore
            dati = notion("POST", f"/databases/{DATABASE_ID}/query", json=corpo)
            for pagina in dati["results"]:
                parti = pagina["properties"].get(COLONNE["uid"], {}).get("rich_text") or []
                testo = "".join(p.get("plain_text", "") for p in parti)
                if testo:
                    ids.add(testo)
                n += 1
            if not dati.get("has_more"):
                break
            cursore = dati["next_cursor"]
        if n >= LIMITE_NOTION:
            sys.exit(f"ERRORE: {disciplina}: {n} righe, è il limite di Notion. Va divisa ancora la lettura.")
    return ids


def testo(v):
    return {"rich_text": [{"text": {"content": str(v)[:2000]}}] if v else []}


def numero(v):
    try:
        return {"number": float(v) if v not in ("", None) else None}
    except ValueError:
        return {"number": None}


def crea_riga(r):
    """Scrive una riga nuova nel database (non modifica e non cancella mai righe esistenti)."""
    props = {
        COLONNE["titolo"]: {"title": [{"text": {"content": f"{r['Nome']} – {r['Disciplina']} {r['Fase']}"[:2000]}}]},
        COLONNE["nome"]: testo(r["Nome"]), COLONNE["noc"]: testo(r["NOC"]),
        COLONNE["id_issf"]: testo(r["ID ISSF"]), COLONNE["membri"]: testo(r["Membri"]),
        COLONNE["id_membri"]: testo(r["ID ISSF membri"]),
        COLONNE["gruppo"]: {"select": {"name": r["Gruppo"]}},
        COLONNE["disciplina"]: {"select": {"name": r["Disciplina"]}},
        COLONNE["gender"]: {"select": {"name": r["Gender"]}},
        COLONNE["fase"]: {"select": {"name": r["Fase"]}},
        COLONNE["livello"]: {"select": {"name": r["Livello"]}},
        COLONNE["torneo"]: {"select": {"name": r["Torneo"].replace(",", " ")[:100]}},
        COLONNE["pos"]: numero(r["Pos"]), COLONNE["punteggio"]: numero(r["Punteggio"]),
        COLONNE["note"]: testo(r["Note"]),
        COLONNE["data"]: {"date": {"start": r["Data"]} if r["Data"] else None},
        COLONNE["fonte"]: {"url": r["Fonte"] or None},
        COLONNE["uid"]: testo(r["ID univoco"]),
    }
    notion("POST", "/pages", json={"parent": {"database_id": DATABASE_ID}, "properties": props})


# ====================================================================== GIRO COMPLETO
COLONNE_CSV = ["ID univoco", "Gara ISSF", "Torneo", "Livello", "Luogo", "Gruppo", "Disciplina", "Gender",
               "Fase", "Data", "Pos", "Nome", "NOC", "ID ISSF", "Membri", "ID ISSF membri",
               "Punteggio", "Note", "Fonte"]


def nome_torneo(gara, liv):
    """'Coppa del Mondo Granada 2026' (come la scherma)."""
    citta = gara["luogo"].split(",")[0].strip()
    return pulisci(f"{liv} {citta} {(gara['inizio'] or '')[:4]}")


def riga_csv(g, torneo, liv, evento, genere, fase, data_fase, r, fonte):
    disciplina, gruppo = EVENTI[evento]
    chiave = r["id_issf"] or (f"PDF:{r['noc']}:{r['nome']}" if "da PDF" in r["note"] else f"{r['noc']} {r['nome']}")
    return {"ID univoco": f"{g['id']}|{evento}|{fase}|{chiave}", "Gara ISSF": g["id"], "Torneo": torneo,
            "Livello": liv, "Luogo": g["luogo"], "Gruppo": gruppo, "Disciplina": disciplina,
            "Gender": GENERI[genere], "Fase": FASI[fase], "Data": data_fase or g["fine"], "Pos": r["pos"],
            "Nome": r["nome"], "NOC": r["noc"], "ID ISSF": r["id_issf"], "Membri": r["membri"],
            "ID ISSF membri": r["id_membri"], "Punteggio": r["punteggio"], "Note": r["note"], "Fonte": fonte}


def esegui(solo_gara=None):
    oggi = date.today()
    gia = set()
    if not DRY_RUN:
        if not NOTION_TOKEN or not DATABASE_ID:
            sys.exit("ERRORE: mancano NOTION_TOKEN o NOTION_DATABASE_ID (Secrets del repository).")
        controlla_colonne()
        gia = id_gia_presenti()
        log(f"Righe già presenti in Notion: {len(gia)}")
    elif NOTION_TOKEN and DATABASE_ID:
        try:                                            # in prova leggo Notion solo per contare i nuovi
            controlla_colonne()
            gia = id_gia_presenti()
            log(f"(prova) Righe già presenti in Notion: {len(gia)}")
        except (RuntimeError, SystemExit) as e:
            log(f"(prova) Notion non letto: {e}")
    gare_pdf = set(leggi_elenco("gare_pdf.txt"))

    gare = elenco_gare()
    log(f"Gare trovate nel calendario ISSF (anno in corso + gare_extra.txt): {len(gare)}")
    if solo_gara and not any(g["id"] == solo_gara for g in gare):
        log(f"ERRORE: la gara {solo_gara} non è nel calendario ISSF dell'anno in corso. Controlla il numero "
            "(è quello nell'indirizzo https://www.issf-sports.org/competitions/<numero>) oppure aggiungilo "
            "a gare_extra.txt.")
        return 1
    uscita, senza_pagine, scritte, errori = [], [], 0, 0
    for g in sorted(gare, key=lambda x: (x["inizio"] or "9999", x["id"])):
        if solo_gara and g["id"] != str(solo_gara):
            continue
        if g.get("extra"):
            info_gara_da_pagina(g)
        liv = livello(g["titolo"])
        if not g["inizio"] or g["inizio"] < DATA_INIZIO or g["inizio"] > oggi.isoformat():
            continue
        if liv not in LIVELLI_AMMESSI:
            if liv is not None or solo_gara:
                log(f"  saltata ({liv or 'non pertinente'}): {g['id']} {g['titolo']}")
            continue
        torneo = nome_torneo(g, liv)
        fasi, libro = fasi_della_gara(g["id"])
        utili = [c for c in fasi if fase_utile(c)]
        log(f"\n[{g['id']}] {g['titolo']} – {g['luogo']} ({g['inizio']} → {g['fine']}) · {liv}")

        # ---- elenco dei "pezzi" da leggere: (evento, genere, fase, data, righe, fonte)
        pezzi = []
        if utili:
            log(f"  pagine risultati: {len(fasi)}, utili (olimpiche senior Q/F): {len(utili)}")
            for c in utili:
                try:
                    intest, righe = leggi_pagina_risultati(scarica(c["url"]) or "")
                except requests.RequestException as e:
                    log(f"    ERRORE {c['evento']} {c['fase']}: {e}")
                    errori += 1
                    continue
                pezzi.append((c["evento"], c["genere"], c["fase"], intest["data"], righe, c["url"]))
        elif g["id"] in gare_pdf and libro:
            log(f"  nessuna pagina di risultati: leggo il Results Book PDF {libro}")
            try:
                blocchi, diagnosi = leggi_pdf(scarica(libro, binario=True) or b"")
            except Exception as e:                       # PDF illeggibile: lo segnalo e vado avanti
                log(f"    ERRORE lettura PDF: {e}")
                errori += 1
                continue
            log("    classifiche trovate nel PDF: " + "; ".join(diagnosi["intestazioni"]))
            log("    righe lette: " + "; ".join(f"{ev} {len(rr)}" for (ev, _), rr in sorted(blocchi.items())))
            for riga in diagnosi["non_lette"]:
                log(f"    riga non riconosciuta: {riga}")
            for riga in diagnosi["sospette"]:
                log(f"    riga con TRAP/SKEET che non è un'intestazione: {riga}")
            for riga in diagnosi["incomplete"]:
                log(f"    intestazione incompleta: {riga}")
            for (evento, genere, fase), righe in righe_da_pdf(blocchi).items():
                pezzi.append((evento, genere, fase, "", righe, libro))   # [DA VERIFICARE] date nel PDF
        else:
            senza_pagine.append(f"{g['id']} {g['titolo']} {g['luogo']}" + (f" · solo PDF: {libro}" if libro else ""))
            continue

        for evento, genere, fase, data_fase, righe, fonte in pezzi:
            nuove = [riga_csv(g, torneo, liv, evento, genere, fase, data_fase, r, fonte) for r in righe]
            visti = set()
            nuove = [n for n in nuove if not (n["ID univoco"] in visti or visti.add(n["ID univoco"]))]
            da_scrivere = [n for n in nuove if n["ID univoco"] not in gia]
            classificati = sum(1 for n in nuove if n["Pos"])
            log(f"    {EVENTI[evento][0]:<28} {GENERI[genere]:<6} {FASI[fase]:<15} {data_fase or '(data gara)':<11}"
                f" righe {len(nuove):>3} (classificati {classificati}) · nuove {len(da_scrivere)}")
            uscita.extend(nuove)
            if DRY_RUN:
                continue
            for n in da_scrivere:
                if minuti() > TEMPO_MAX_MINUTI:
                    log(f"ATTENZIONE: fermo dopo {TEMPO_MAX_MINUTI:.0f} minuti; il prossimo lancio riprende da qui.")
                    return chiudi(uscita, senza_pagine, scritte, errori + 1)
                try:
                    crea_riga(n)
                    gia.add(n["ID univoco"])
                    scritte += 1
                    time.sleep(PAUSA_NOTION)
                except RuntimeError as e:
                    log(f"      Errore su {n['Nome']}: {e}")
                    errori += 1
    return chiudi(uscita, senza_pagine, scritte, errori)


def chiudi(uscita, senza_pagine, scritte, errori):
    """CSV di controllo e riepilogo finale."""
    with open(CARTELLA / "prova_shooting.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLONNE_CSV, delimiter=";")
        w.writeheader()
        w.writerows(uscita)
    log("\n" + "=" * 78)
    log("RIEPILOGO")
    log("=" * 78)
    log(f"Righe lette dal sito: {len(uscita)} · gare: {len({r['Gara ISSF'] for r in uscita})}")
    for gruppo in ("Tiro a segno", "Tiro a volo"):
        log(f"  {gruppo}: {sum(1 for r in uscita if r['Gruppo'] == gruppo)} righe")
    log(f"ID univoci ripetuti: {len(uscita) - len({r['ID univoco'] for r in uscita})} (deve essere 0)")
    log(f"Righe senza ID ISSF né membri: {sum(1 for r in uscita if not r['ID ISSF'] and not r['Membri'])}"
        f" (di cui da PDF: {sum(1 for r in uscita if 'da PDF' in r['Note'])})")
    note = {}
    for r in uscita:
        for n in r["Note"].split():
            note[n] = note.get(n, 0) + 1
    log("Note trovate: " + (", ".join(f"{k} {v}" for k, v in sorted(note.items())) or "nessuna"))
    if senza_pagine:
        log("\nGare ammesse SENZA pagine di risultati utili (non lette):")
        for s in senza_pagine:
            log(f"  · {s}")
    podi = [r for r in uscita if r["NOC"] == "ITA" and r["Fase"] == "Finale" and r["Pos"] in ("1", "2", "3")]
    log(f"\nControllo a campione · podi italiani nelle finali: {len(podi)}")
    for r in podi[:25]:
        log(f"  {r['Pos']}° {r['Nome']} – {r['Disciplina']} {r['Gender']} – {r['Torneo']}")
    if DRY_RUN:
        log("\nPROVA terminata: nessuna scrittura su Notion. File: prova_shooting.csv, rapporto_shooting.txt.")
    else:
        log(f"\nFatto. Righe scritte in Notion: {scritte}. Errori: {errori}. Minuti: {minuti():.0f}.")
    return 1 if errori or not uscita else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--solo-gara", help="numero della gara ISSF (es. 3280)")
    ap.add_argument("--da-file", help="pagina risultati salvata da analizzare (collaudo senza rete)")
    ap.add_argument("--da-pdf", help="Results Book PDF salvato da analizzare (collaudo senza rete)")
    args = ap.parse_args()
    log(f"Agente Shooting 0.3.2 · {'SOLO PROVA (non scrive su Notion)' if DRY_RUN else 'SCRITTURA su Notion'}"
        f" · {datetime.now():%d/%m/%Y %H:%M}")
    if args.da_file:
        intest, righe = leggi_pagina_risultati(Path(args.da_file).read_text(encoding="utf-8"))
        log(f"{intest}")
        for r in righe:
            log(f"  {r['pos']:>3} {r['nome']:<32} {r['noc']:<4} {r['id_issf']:<18} {r['punteggio']:>6} "
                f"{r['note']:<6} {r['membri']}")
        return 0
    if args.da_pdf:
        blocchi, diagnosi = leggi_pdf(Path(args.da_pdf).read_bytes())
        log("Classifiche: " + "; ".join(diagnosi["intestazioni"]))
        for (ev, gen, fase), righe in righe_da_pdf(blocchi).items():
            log(f"{ev} {gen} {fase}: {len(righe)} righe · prime: {[(r['pos'], r['nome'], r['punteggio']) for r in righe[:3]]}")
        for riga in diagnosi["non_lette"]:
            log(f"  non riconosciuta: {riga}")
        return 0
    solo_gara = None
    if args.solo_gara and args.solo_gara.strip():
        # tiene solo il numero: "3375", " 3375 " e "solo_gara = 3375" valgono tutti 3375
        numero = re.search(r"\d+", args.solo_gara)
        if not numero:
            log(f"ERRORE: nel campo solo_gara c'è «{args.solo_gara}», ma serve il numero della gara (es. 3375).")
            return 1
        solo_gara = numero.group(0)
        log(f"Solo la gara {solo_gara}")
    return esegui(solo_gara)


if __name__ == "__main__":
    codice = 1
    try:
        codice = main()
    except SystemExit as e:
        codice = e.code if isinstance(e.code, int) else 1
        if not isinstance(e.code, int):
            log(str(e.code))
    except Exception:                       # qualsiasi errore finisce nel rapporto
        import traceback
        log(traceback.format_exc())
    finally:
        (CARTELLA / "rapporto_shooting.txt").write_text("\n".join(_righe_log) + "\n", encoding="utf-8")
    sys.exit(codice)
