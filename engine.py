# -*- coding: utf-8 -*-
"""
Motore avanzato di analisi (con chunking >512 token e supporto TUTTO MAIUSCOLO),
post-processing, anonimizzazione reversibile e de-anonimizzazione.
"""
import re
from typing import List, Dict, Any, Tuple


# ---------------------------------------------------------------------------
# Validatori matematici locali (per estendere il layer regex anche a formati
# con spazi/prefissi non coperti dal regex base di pii_ibrido.py)
# ---------------------------------------------------------------------------

def _iban_valido(s: str) -> bool:
    clean = re.sub(r"[\s\-]", "", s).upper()
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", clean):
        return False
    riord = clean[4:] + clean[:4]
    try:
        return int("".join(str(int(c, 36)) for c in riord)) % 97 == 1
    except ValueError:
        return False


def _piva_valida(s: str) -> bool:
    cifre = re.sub(r"\D", "", s)
    if len(cifre) != 11:
        return False
    tot = 0
    for i, c in enumerate(cifre[:10]):
        n = int(c)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        tot += n
    return (10 - tot % 10) % 10 == int(cifre[10])


def _luhn_valido(s: str) -> bool:
    cifre = [int(c) for c in re.sub(r"\D", "", s)]
    if not (13 <= len(cifre) <= 19):
        return False
    tot, par = 0, len(cifre) % 2
    for i, n in enumerate(cifre):
        if i % 2 == par:
            n *= 2
            if n > 9:
                n -= 9
        tot += n
    return tot % 10 == 0


def _ipv4_valido(s: str) -> bool:
    parts = s.strip().split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if not p.isdigit():
            return False
        v = int(p)
        if not (0 <= v <= 255):
            return False
    return True


def _data_numerica_valida(s: str) -> bool:
    """Verifica che una data dd/mm/yyyy, dd.mm.yyyy o yyyy-mm-dd sia reale (esclude 2016/679, 06/55443322)."""
    s = s.strip()
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return 1900 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return 1900 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31
    return False


# ---------------------------------------------------------------------------
# Regole strutturate aggiuntive ad alta precisione
# ---------------------------------------------------------------------------

_MESI_IT = (
    r"gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|"
    r"settembre|ottobre|novembre|dicembre"
)

_RX_IBAN_SPAZIATO = re.compile(
    r"\b[A-Za-z]{2}\s?[0-9]{2}(?:[\s\-]?[A-Za-z0-9]{1,5}){3,8}\b"
)
_RX_IBAN_CON_ETICHETTA = re.compile(
    r"\bIBAN\s*[:\s\-]*([A-Za-z]{2}\s?[0-9]{2}(?:[\s\-]?[A-Za-z0-9]{1,5}){3,8})\b",
    re.IGNORECASE,
)
_RX_PIVA_IT = re.compile(
    r"\bIT[\s\-]?[0-9]{11}\b", re.IGNORECASE
)
_RX_CF_CON_ETICHETTA = re.compile(
    r"(?:C\.?\s*F\.?|Codice\s+Fiscale|RegCode)\s*[:\s\-]*\b([A-Za-z]{6}[0-9]{2}[A-Za-z][0-9]{2}[A-Za-z][0-9]{3}[A-Za-z])\b",
    re.IGNORECASE,
)
_RX_CARTA_CON_ETICHETTA = re.compile(
    r"(?:carta(?:\s+di\s+credito)?|card)\s*(?:n\.?\s*)?[:\s\-]*([0-9]{4}[\s\-][0-9]{4}[\s\-][0-9]{4}[\s\-][0-9]{3,4})\b",
    re.IGNORECASE,
)
_RX_DATETIME_ISO = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_RX_DATE_NUM = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/\.\-]\d{1,2}[/\.\-]\d{4})\b"
)
_RX_DATE_TESTUALE = re.compile(
    r"\b([0-3]?\d)\s+(" + _MESI_IT + r")\s+(\d{4})\b",
    re.IGNORECASE,
)
_RX_PHONE_IT = re.compile(
    r"(?<!\w)("
    r"\+39[\.\s\-]?\d{2,4}(?:[\.\s\-]?\d{2,4}){2,4}"
    r"|\+\d{1,3}\.\d{6,12}"
    r"|\(0\d{1,3}\)\s*\d{5,8}"
    r"|3\d{2}[\.\s\-]\d{3}[\.\s\-]\d{3,4}"
    r"|3\d{2}[\.\s\-]\d{6,7}"
    r"|0\d{1,3}[/\.\-\s]\d{5,8}"
    r")(?!\w)"
)
_RX_ADDRESS_IT = re.compile(
    r"\b(?:viale|via|piazza|piazzale|corso|largo|vicolo|strada|contrada|borgo|lungotevere|lungomare|circonvallazione)\s+"
    r"(?:[A-Za-zÀ-ÿ'\.]+\s+){0,5}[A-Za-zÀ-ÿ'\.]+"
    r"(?:"
        r"\s*,?\s*(?:n\.?\s*)?\d{1,4}(?:\s*/\s*[A-Za-z0-9]{1,3})?"
        r"(?:\s*,\s*(?:int(?:erno)?\.?|scala|piano|sc\.?)\s*[A-Za-z0-9]{1,4})*"
        r"(?:"
            r"\s*[-,]\s*\d{5}\s+[A-Za-zÀ-ÿ'\-\s]{2,25}(?:\s*\([A-Z]{2}\))?"
            r"|\s+a\s+[A-Za-zÀ-ÿ'\-]{2,25}(?:\s*\(\d{5}\))?"
            r"|\s*,\s*[A-Za-zÀ-ÿ'\-]{2,25}(?:\s*\([A-Z]{2}\))?"
        r")?"
    r"|"
        r"\s*[-,]\s*\d{5}\s+[A-Za-zÀ-ÿ'\-\s]{2,25}(?:\s*\([A-Z]{2}\))?"
    r")",
    re.IGNORECASE,
)
_RX_COMPANY_IT = re.compile(
    r"\b([A-ZÀ-Ý][A-Za-zÀ-ÿ0-9&'\.\-]+(?:\s+[A-ZÀ-Ý][A-Za-zÀ-ÿ0-9&'\.\-]+){0,4}\s+(?:S\.?r\.?l\.?s?\.?|S\.?p\.?A\.?|S\.?n\.?c\.?|S\.?a\.?s\.?|S\.?c\.?a\.?r\.?l\.?))(?=\s|[,;:\)\.]|$)"
)
_RX_SOCIAL_HANDLE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])@[A-Za-z0-9_][A-Za-z0-9_\.]{2,30}\b"
)
_RX_GPS_COORDS = re.compile(
    r"\b\d{1,2}\.\d{3,7}\s*°?\s*[NS]\s*,\s*\d{1,3}\.\d{3,7}\s*°?\s*[EW]\b"
)
_RX_TIME_CON_CONTESTO = re.compile(
    r"\b(?:alle\s+ore|alle|ore)\s+([0-2]?\d:[0-5]\d(?::[0-5]\d)?)\b",
    re.IGNORECASE,
)
_RX_TITOLO_PERSONA = re.compile(
    r"\b(?:dott\.?ssa|dott\.?|prof\.?ssa|prof\.?|avv\.?|ing\.?|arch\.?|geom\.?|sig\.?ra|sig\.?|collaboratrice|collaboratore)\s+"
    r"([A-ZÀ-Ý][a-zà-ÿ']{2,20})\s+([A-ZÀ-Ý][a-zà-ÿ']{2,20}(?:\s+[A-ZÀ-Ý][a-zà-ÿ']{2,20})?)\b"
)
_RX_ISTITUTO_SCOLASTICO = re.compile(
    r"\b((?:Istituto\s+Comprensivo|Liceo(?:\s+(?:Classico|Scientifico|Linguistico|Artistico))?|Scuola\s+(?:Elementare|Media|Primaria|Secondaria|Materna)|Università(?:\s+degli\s+Studi\s+di)?)\s+[A-ZÀ-Ý][A-Za-zÀ-ÿ'\.\-\s]{2,40}?)(?=[,;\.\)\n]|$)"
)
_RX_DOC_ID = re.compile(
    r"(?:patente(?:\s+di\s+guida)?|carta\s+d['’]identit[aà]|C\.?I\.?E\.?|passaporto)\s*(?:n\.?\s*)?[:\s\-]*([A-Z0-9]{7,10})\b",
    re.IGNORECASE,
)
_RX_TARGA = re.compile(
    r"(?:targat[oa]|targa)\s*(?:n\.?\s*)?[:\s\-]*([A-Z]{2}\s?[0-9]{3}\s?[A-Z]{2})\b",
    re.IGNORECASE,
)
_RX_IPV4 = re.compile(
    r"(?<!\w)(?:IP\s*[:\s]*)?(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?!\w)",
    re.IGNORECASE,
)

# Campi strutturati dove compare un nome completo di persona (es. "Emessa a: Francesca Romana Moretti")
_RX_CAMPO_PERSONA = re.compile(
    r"(?:^|[\n\-\|;]\s*)(?:Registrante|Destinatario|Paziente|Conducente|Emessa\s+a|Intestatario|Richiedente|Titolare)\s*:\s*"
    r"([A-Za-zÀ-ÿ']+(?:\s+[A-Za-zÀ-ÿ']+){1,3})(?=\s*(?:,|\(|\n|$))",
    re.IGNORECASE,
)

# Tipi che per natura DEVONO contenere cifre e NON lettere arbitrarie
_TIPI_NUMERICI = {
    "PHONENUMBER",
    "PHONEIMEI",
    "CREDITCARDNUMBER",
    "CREDITCARDCVV",
    "ACCOUNTNUMBER",
    "ZIPCODE",
    "PIN",
    "AGE",
    "AMOUNT",
    "BUILDINGNUMBER",
    "SSN",
}

# Tipi di entita' che ha senso propagare su occorrenze identiche nel testo
_TIPI_PROPAGABILI = {
    "FIRSTNAME",
    "LASTNAME",
    "MIDDLENAME",
    "COMPANYNAME",
    "USERNAME",
    "EMAIL",
    "CODICE_FISCALE",
    "PARTITA_IVA",
    "IBAN",
    "PHONENUMBER",
    "DOC_ID",
    "VEHICLEVRM",
}

# Parole che NON sono mai nomi di persona nei campi strutturati
_STOPWORDS_PERSONA = {
    "societa", "società", "srl", "spa", "snc", "sas", "ente", "comune",
    "ministero", "azienda", "studio", "ufficio", "reparto", "ospedale",
    "italia", "roma", "milano", "napoli", "torino", "firenze", "bologna",
}


def _estrai_regex_extra(testo: str) -> List[Dict[str, Any]]:
    """Estrae entita' strutturate ad alta precisione che integrano pii_ibrido.py."""
    trovati: List[Dict[str, Any]] = []

    # 1. IBAN anche con spazi/trattini (validato matematicamente mod 97, oppure con etichetta esplicita 'IBAN')
    for m in _RX_IBAN_SPAZIATO.finditer(testo):
        if _iban_valido(m.group()):
            trovati.append({
                "tipo": "IBAN", "valore": m.group().strip(),
                "inizio": m.start(), "fine": m.end(), "fonte": "regex", "score": 1.0,
            })
    for m in _RX_IBAN_CON_ETICHETTA.finditer(testo):
        clean = re.sub(r"[\s\-]", "", m.group(1)).upper()
        if 15 <= len(clean) <= 34:
            trovati.append({
                "tipo": "IBAN", "valore": m.group(1).strip(),
                "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
            })

    # 2. Partita IVA con prefisso IT (validata matematicamente)
    for m in _RX_PIVA_IT.finditer(testo):
        if _piva_valida(m.group()):
            trovati.append({
                "tipo": "PARTITA_IVA", "valore": m.group().strip(),
                "inizio": m.start(), "fine": m.end(), "fonte": "regex", "score": 1.0,
            })

    # 3. Codice Fiscale esplicitamente etichettato (copre anche eventuali refusi nell'ultima lettera / omocodie)
    for m in _RX_CF_CON_ETICHETTA.finditer(testo):
        trovati.append({
            "tipo": "CODICE_FISCALE", "valore": m.group(1),
            "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
        })

    # 4. Carta di credito esplicitamente etichettata (o Luhn valida)
    for m in _RX_CARTA_CON_ETICHETTA.finditer(testo):
        val = m.group(1).strip()
        if _luhn_valido(val) or len(re.sub(r"\D", "", val)) == 16:
            trovati.append({
                "tipo": "CARTA_CREDITO", "valore": val,
                "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
            })

    # 5. Date e timestamp ISO / numeriche / testuali italiane
    for m in _RX_DATETIME_ISO.finditer(testo):
        trovati.append({
            "tipo": "DATETIME", "valore": m.group(),
            "inizio": m.start(), "fine": m.end(), "fonte": "regex", "score": 1.0,
        })
    for m in _RX_DATE_NUM.finditer(testo):
        if _data_numerica_valida(m.group()):
            trovati.append({
                "tipo": "DATE", "valore": m.group(),
                "inizio": m.start(), "fine": m.end(), "fonte": "regex", "score": 1.0,
            })
    for m in _RX_DATE_TESTUALE.finditer(testo):
        giorno = int(m.group(1))
        anno = int(m.group(3))
        if 1 <= giorno <= 31 and 1900 <= anno <= 2100:
            trovati.append({
                "tipo": "DATE", "valore": m.group(),
                "inizio": m.start(), "fine": m.end(), "fonte": "regex", "score": 1.0,
            })

    # 6. Telefoni italiani (fissi, mobili, +39., 06/..., 347-987-6543, 339.123.4567)
    for m in _RX_PHONE_IT.finditer(testo):
        val = m.group(1).strip()
        cifre = re.sub(r"\D", "", val)
        # Evita di catturare date o numeri troppo corti/lunghi
        if 8 <= len(cifre) <= 13 and not _data_numerica_valida(val):
            trovati.append({
                "tipo": "PHONENUMBER", "valore": val,
                "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
            })

    # 7. Indirizzi italiani completi
    for m in _RX_ADDRESS_IT.finditer(testo):
        trovati.append({
            "tipo": "ADDRESS", "valore": m.group().strip(),
            "inizio": m.start(), "fine": m.end(), "fonte": "regex", "score": 1.0,
        })

    # 8. Documenti d'identità (patente, CIE, passaporto) e targhe italiane in contesto esplicito
    for m in _RX_DOC_ID.finditer(testo):
        val = m.group(1).strip()
        if any(c.isdigit() for c in val) and any(c.isalpha() for c in val):
            trovati.append({
                "tipo": "DOC_ID", "valore": val,
                "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
            })
    for m in _RX_TARGA.finditer(testo):
        trovati.append({
            "tipo": "VEHICLEVRM", "valore": m.group(1).strip(),
            "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
        })

    # 9. IPv4 validi (esclude versioni software e numeri di telefono 339.123.4567)
    for m in _RX_IPV4.finditer(testo):
        ip_str = m.group(1)
        if _ipv4_valido(ip_str):
            contesto_prima = testo[max(0, m.start() - 15):m.start()].lower()
            if "version" not in contesto_prima:
                trovati.append({
                    "tipo": "IPADDRESS", "valore": ip_str,
                    "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
                })

    # 10. Aziende italiane con forma societaria (S.r.l., S.p.A., ecc.)
    for m in _RX_COMPANY_IT.finditer(testo):
        trovati.append({
            "tipo": "COMPANYNAME", "valore": m.group(1).strip(),
            "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
        })

    # 11. Handle social (@username) — esclusi gli indirizzi email
    for m in _RX_SOCIAL_HANDLE.finditer(testo):
        trovati.append({
            "tipo": "USERNAME", "valore": m.group(),
            "inizio": m.start(), "fine": m.end(), "fonte": "regex", "score": 1.0,
        })

    # 12. Coordinate geografiche GPS (es. 41.8337° N, 12.4722° E)
    for m in _RX_GPS_COORDS.finditer(testo):
        trovati.append({
            "tipo": "NEARBYGPSCOORDINATE", "valore": m.group(),
            "inizio": m.start(), "fine": m.end(), "fonte": "regex", "score": 1.0,
        })

    # 13. Istituti scolastici / universita' con nome proprio
    for m in _RX_ISTITUTO_SCOLASTICO.finditer(testo):
        trovati.append({
            "tipo": "COMPANYNAME", "valore": m.group(1).strip(),
            "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
        })

    # 14. Nomi e cognomi preceduti da titolo professionale / ruolo esplicito (dott., prof., avv., collaboratrice...)
    for m in _RX_TITOLO_PERSONA.finditer(testo):
        fn, ln = m.group(1), m.group(2)
        if fn.lower() not in _STOPWORDS_PERSONA and ln.lower() not in _STOPWORDS_PERSONA:
            trovati.append({
                "tipo": "FIRSTNAME", "valore": fn,
                "inizio": m.start(1), "fine": m.end(1), "fonte": "regex", "score": 1.0,
            })
            trovati.append({
                "tipo": "LASTNAME", "valore": ln,
                "inizio": m.start(2), "fine": m.end(2), "fonte": "regex", "score": 1.0,
            })

    return trovati


# ---------------------------------------------------------------------------
# Chunking con overlap (>512 token) + Case-recovery per righe TUTTO MAIUSCOLO
# ---------------------------------------------------------------------------

def _split_in_chunks(testo: str, max_chars: int = 1100, overlap: int = 200) -> List[Tuple[int, str]]:
    """
    Divide testi lunghi in finestre di ~1100 caratteri (ben sotto il limite di 512 token
    di DistilBERT) con overlap per non spezzare entita' ai bordi.
    """
    n = len(testo)
    if n <= max_chars:
        return [(0, testo)]

    chunks: List[Tuple[int, str]] = []
    start = 0
    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            # Cerca un confine naturale (a capo, punto+spazio, spazio)
            cut = testo.rfind("\n", start + max_chars // 2, end)
            if cut == -1:
                cut = testo.rfind(". ", start + max_chars // 2, end)
                if cut != -1:
                    cut += 1
            if cut == -1:
                cut = testo.rfind(" ", start + max_chars // 2, end)
            if cut != -1 and cut > start:
                end = cut
        chunks.append((start, testo[start:end]))
        if end >= n:
            break
        next_start = max(start + 1, end - overlap)
        # Riallinea next_start all'inizio della parola successiva
        while next_start < end and testo[next_start - 1].isalnum() and testo[next_start].isalnum():
            next_start += 1
        start = next_start
    return chunks


def _titolizza_righe_maiuscole(testo: str) -> Tuple[str, bool]:
    """
    Trasforma le parole in TUTTO MAIUSCOLO (>= 3 lettere, es. 'GIUSEPPE VERDI') in
    Title Case ('Giuseppe Verdi') preservando ESATTAMENTE la lunghezza in caratteri
    cosi' gli offset combaciano 1:1 col testo originale.
    Non tocca codici alfanumerici (CF, IBAN, sigle di 2 lettere come IT/RM).
    """
    cambiato = False

    def _repl(m: re.Match) -> str:
        nonlocal cambiato
        w = m.group(0)
        if len(w) >= 3 and w.isalpha() and w.isupper():
            cambiato = True
            return w[0] + w[1:].lower()
        return w

    nuovo = re.sub(r"\b[A-ZÀ-Ý]{3,}\b", _repl, testo)
    return nuovo, cambiato


def analizza_con_chunking(detector: Any, testo: str) -> List[Dict[str, Any]]:
    """
    Esegue detector.analizza() superando il limite di 512 token tramite chunking con overlap,
    e aggiunge una passata case-recovered sulle parti scritte in TUTTO MAIUSCOLO.
    """
    if not testo or not testo.strip():
        return []

    tutti: List[Dict[str, Any]] = []
    chunks = _split_in_chunks(testo, max_chars=1100, overlap=200)

    for offset, chunk_text in chunks:
        dets = detector.analizza(chunk_text)
        for d in dets:
            copia = dict(d)
            copia["inizio"] = int(copia["inizio"]) + offset
            copia["fine"] = int(copia["fine"]) + offset
            tutti.append(copia)

        # Passata ausiliaria per testi/righe TUTTO MAIUSCOLO (DistilBERT è cased)
        chunk_title, modificato = _titolizza_righe_maiuscole(chunk_text)
        if modificato:
            dets_upper = detector.analizza(chunk_title)
            for d in dets_upper:
                if d.get("fonte") != "modello":
                    continue
                if d.get("tipo") not in ("FIRSTNAME", "LASTNAME", "MIDDLENAME", "CITY", "STREET", "COMPANYNAME"):
                    continue
                if float(d.get("score", 0.0)) < 0.70:
                    continue
                copia = dict(d)
                copia["inizio"] = int(copia["inizio"]) + offset
                copia["fine"] = int(copia["fine"]) + offset
                copia["valore"] = testo[copia["inizio"]:copia["fine"]]
                tutti.append(copia)

    return tutti


# ---------------------------------------------------------------------------
# Post-processing avanzato
# ---------------------------------------------------------------------------

def _stessa_parola(testo: str, fine_a: int, inizio_b: int, val_b: str) -> bool:
    """Determina se due span toccano o spezzano la stessa parola (es. 'Pale' + '##strina')."""
    if val_b.startswith("##") and inizio_b <= fine_a:
        return True
    if inizio_b < fine_a:
        return True
    if inizio_b == fine_a and fine_a > 0 and inizio_b < len(testo):
        if testo[fine_a - 1].isalnum() and testo[inizio_b].isalnum():
            return True
    return False


def _espandi_a_parola_intera(testo: str, inizio: int, fine: int, tipo: str) -> Tuple[int, int]:
    """
    Espande eventuali subword troncati dal filtro di soglia (es. 'Mann' -> 'Mannucci'
    o '##6-11-13...' -> '2026-11-13...') fino ai confini naturali della parola.
    """
    n = len(testo)
    s, e = inizio, fine

    if tipo in ("DATE", "DATETIME", "TIME"):
        while s > 0 and (testo[s - 1].isalnum() or testo[s - 1] in "-/:+.TZ"):
            s -= 1
        while e < n and (testo[e].isalnum() or testo[e] in "-/:+.TZ"):
            e += 1
        return s, e

    if tipo == "AMOUNT":
        # Espandi importi numerici completi (es. "84.720," -> "84.720,55", ".450" -> "12.450,00")
        while s > 0 and (testo[s - 1].isdigit() or testo[s - 1] in ".,"):
            s -= 1
        while e < n and (testo[e].isdigit() or testo[e] in ".,"):
            e += 1
        # Rimuovi eventuale punteggiatura finale non seguita da cifre
        while e > s and testo[e - 1] in ".,":
            e -= 1
        while s < e and testo[s] in ".,":
            s += 1
        return s, e

    while s > 0 and testo[s - 1].isalnum() and testo[s].isalnum():
        s -= 1
    while e < n and e > 0 and testo[e - 1].isalnum() and testo[e].isalnum():
        e += 1
    return s, e


def _rilevamento_modello_valido(testo: str, inizio: int, fine: int, valore: str, tipo: str, score: float) -> bool:
    """
    Scarta falsi positivi evidenti del modello neurale:
      - 'Reg' / 'U1A234567B' / '0800A1234567890' come PHONENUMBER
      - '998877' (PRD-998877) / '456789' (lotto 456789) come SSN
      - '2016/679' (Regolamento Europeo) come DATE
      - '339.123.4567' o '2.14.1' come IPADDRESS
    """
    v = valore.strip()
    if len(v) <= 2:
        return False

    t = tipo.upper()
    contesto_prima = testo[max(0, inizio - 28):inizio].lower()

    if t == "PHONENUMBER":
        # Un numero di telefono non contiene lettere (esclude 'Reg', 'U1A234567B', '0800A1234567890', 'X054...')
        if any(c.isalpha() for c in v):
            return False
        cifre = sum(1 for c in v if c.isdigit())
        if cifre < 7:
            return False
        # Esclude falsi positivi su codici prodotto/lotto/impegnativa/verbale
        if re.search(r"(?:lotto|prodotto|impegnativa|verbale|fattura|n\.\s*)$", contesto_prima.strip()):
            return False

    elif t == "SSN":
        # In Italia non esiste il Social Security Number USA: il modello spesso etichetta
        # codici prodotto (PRD-998877), lotti (lotto 456789) o numeri di protocollo come SSN.
        if re.search(r"(?:prd\-|lotto|codice\s+prodotto|versione|protocollo|verbale|fattura|n\.\s*)$", contesto_prima.strip()):
            return False
        # Accetta solo se sembra un vero codice SSN (XXX-XX-XXXX) o ha almeno 9 cifre
        if not re.fullmatch(r"\d{3}-\d{2}-\d{4}", v) and sum(1 for c in v if c.isdigit()) < 9:
            return False

    elif t == "IPADDRESS":
        if not _ipv4_valido(v):
            return False

    elif t == "EMAIL":
        if "@" not in v or "." not in v.split("@")[-1]:
            return False

    elif t in ("CURRENCY", "CURRENCYCODE"):
        _valute_note = {
            "eur", "usd", "gbp", "chf", "jpy", "cad", "aud", "cny", "btc", "eth",
            "euro", "dollaro", "dollari", "sterlina", "sterline", "franco", "franchi",
        }
        if v.lower() not in _valute_note:
            return False

    elif t in ("DATE", "DATETIME", "TIME"):
        if t == "DATE":
            # Esclude numeri di legge/regolamento/verbale come "2016/679" o "2026/00451" o telefoni "06/55443322"
            if re.fullmatch(r"\d+/\d+", v):
                return False
            if re.search(r"(?:regolamento|legge|decreto|verbale|fattura|circolare|delibera|n\.\s*)$", contesto_prima.strip()):
                return False
        cifre = sum(1 for c in v if c.isdigit())
        if cifre == 0 and not re.search(
            r"\b(?:" + _MESI_IT + r"|luned[iì]|marted[iì]|mercoled[iì]|gioved[iì]|venerd[iì]|sabato|domenica)\b",
            v,
            re.IGNORECASE,
        ):
            return False

    elif t in _TIPI_NUMERICI:
        if sum(1 for c in v if c.isdigit()) == 0:
            return False

    return True


def _completa_campi_persona(testo: str, final_dets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Sulle righe con etichetta esplicita di persona (es. 'Emessa a: Francesca Romana Moretti',
    'Destinatario: GIUSEPPE VERDI'), se il modello ha rilevato solo una parte del nome o l'ha
    perso per maiuscole/minuscole, completa i token mancanti del nome/cognome.
    """
    coperti = set()
    for d in final_dets:
        coperti.update(range(d["inizio"], d["fine"]))

    aggiunti: List[Dict[str, Any]] = []
    for m in _RX_CAMPO_PERSONA.finditer(testo):
        span_text = m.group(1)
        base_start = m.start(1)
        parole = list(re.finditer(r"[A-Za-zÀ-ÿ']+", span_text))
        if not (2 <= len(parole) <= 4):
            continue
        # Ignora se contiene parole aziendali/geografiche
        if any(p.group(0).lower() in _STOPWORDS_PERSONA for p in parole):
            continue
        # Verifica che tutte le parole inizino con maiuscola (Title Case o TUTTO MAIUSCOLO)
        if not all(p.group(0)[0].isupper() for p in parole):
            continue

        # Se almeno una parola non e' ancora coperta, aggiungi le parole mancanti
        for idx, p in enumerate(parole):
            s = base_start + p.start()
            e = base_start + p.end()
            if not (set(range(s, e)) & coperti):
                tipo = "FIRSTNAME" if idx == 0 else "LASTNAME"
                coperti.update(range(s, e))
                aggiunti.append({
                    "tipo": tipo,
                    "valore": testo[s:e],
                    "inizio": s,
                    "fine": e,
                    "fonte": "modello",
                    "score": 0.90,
                })

    if aggiunti:
        final_dets.extend(aggiunti)
        final_dets.sort(key=lambda x: x["inizio"])
    return final_dets


def post_processa_rilevamenti(testo: str, raw_dets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Corregge i bug noti del modello e integra le regole strutturate italiane:
      1. Aggiunge rilevamenti deterministici (IBAN spaziati, P.IVA IT..., telefoni italiani,
         date ISO/IT, indirizzi completi, documenti d'identita' e targhe in contesto).
      2. Unisce subword spezzati ('Pale' + '##strina') ed espande frammenti troncati ('Mann' -> 'Mannucci').
      3. Scarta falsi positivi evidenti ('Reg' come PHONENUMBER, '998877' come SSN, '2016/679' come DATE).
      4. Fa vincere SEMPRE fonte='regex' su fonte='modello'.
      5. Completa eventuali nomi parziali in campi etichettati e propaga le entita' ripetute.
    """
    regex_dets: List[Dict[str, Any]] = []
    model_dets: List[Dict[str, Any]] = []

    for d in (raw_dets or []):
        copia = dict(d)
        copia["inizio"] = int(copia["inizio"])
        copia["fine"] = int(copia["fine"])
        copia["score"] = float(copia.get("score", 1.0))
        val_raw = str(copia.get("valore", ""))
        copia["_had_hash"] = val_raw.startswith("##")
        pulito = val_raw.lstrip("#").strip()
        slice_testo = testo[copia["inizio"]:copia["fine"]]
        copia["valore"] = slice_testo if slice_testo else pulito

        if copia.get("fonte") == "regex":
            regex_dets.append(copia)
        else:
            model_dets.append(copia)

    # 1. Aggiungi regole regex strutturate supplementari
    regex_dets.extend(_estrai_regex_extra(testo))

    # 2. Ordina e deduplica/unisci rilevamenti del modello (anche da chunk sovrapposti)
    model_dets.sort(key=lambda x: (x["inizio"], -(x["fine"] - x["inizio"]), -x["score"]))
    merged_model: List[Dict[str, Any]] = []
    for cur in model_dets:
        if not merged_model:
            merged_model.append(cur)
            continue
        prev = merged_model[-1]
        raw_val_cur = "##" + cur["valore"] if cur.get("_had_hash") else cur["valore"]

        if cur["inizio"] < prev["fine"]:
            len_prev = prev["fine"] - prev["inizio"]
            len_cur = cur["fine"] - cur["inizio"]
            span_unito = testo[min(prev["inizio"], cur["inizio"]):max(prev["fine"], cur["fine"])]
            if not re.search(r"\s", span_unito):
                nuovo_inizio = min(prev["inizio"], cur["inizio"])
                nuovo_fine = max(prev["fine"], cur["fine"])
                if len_cur > len_prev or (len_cur == len_prev and cur["score"] > prev["score"]):
                    prev["tipo"] = cur["tipo"]
                prev["inizio"] = nuovo_inizio
                prev["fine"] = nuovo_fine
                prev["valore"] = testo[nuovo_inizio:nuovo_fine]
                prev["score"] = max(prev["score"], cur["score"])
            else:
                if len_cur > len_prev or (len_cur == len_prev and cur["score"] > prev["score"]):
                    merged_model[-1] = cur
        elif _stessa_parola(testo, prev["fine"], cur["inizio"], raw_val_cur):
            len_prev = prev["fine"] - prev["inizio"]
            len_cur = cur["fine"] - cur["inizio"]
            if len_cur > len_prev * 2 and cur["score"] > prev["score"]:
                prev["tipo"] = cur["tipo"]
            prev["fine"] = cur["fine"]
            prev["valore"] = testo[prev["inizio"]:prev["fine"]]
            prev["score"] = (prev["score"] + cur["score"]) / 2.0
        else:
            merged_model.append(cur)

    # 2b. Espandi i rilevamenti del modello ai confini della parola intera se troncati
    expanded_model: List[Dict[str, Any]] = []
    for m in merged_model:
        s_exp, e_exp = _espandi_a_parola_intera(testo, m["inizio"], m["fine"], m["tipo"])
        m["inizio"] = s_exp
        m["fine"] = e_exp
        m["valore"] = testo[s_exp:e_exp]
        if expanded_model and m["inizio"] < expanded_model[-1]["fine"]:
            prev = expanded_model[-1]
            nuovo_s = min(prev["inizio"], m["inizio"])
            nuovo_e = max(prev["fine"], m["fine"])
            prev["inizio"] = nuovo_s
            prev["fine"] = nuovo_e
            prev["valore"] = testo[nuovo_s:nuovo_e]
            prev["score"] = max(prev["score"], m["score"])
        else:
            expanded_model.append(m)

    # 3. Risolvi sovrapposizioni tra regex_dets stessi (tieni il piu' lungo)
    regex_dets.sort(key=lambda x: (x["inizio"], -(x["fine"] - x["inizio"])))
    merged_regex: List[Dict[str, Any]] = []
    for r in regex_dets:
        if not merged_regex:
            merged_regex.append(r)
            continue
        prev = merged_regex[-1]
        if r["inizio"] < prev["fine"]:
            if (r["fine"] - r["inizio"]) > (prev["fine"] - prev["inizio"]):
                merged_regex[-1] = r
        else:
            merged_regex.append(r)

    # 4. Fai vincere SEMPRE fonte='regex' su fonte='modello', e applica il filtro anti-falsi-positivi
    final_dets: List[Dict[str, Any]] = list(merged_regex)
    for m in expanded_model:
        m.pop("_had_hash", None)
        val_clean = m["valore"].replace("##", "").strip()
        m["valore"] = testo[m["inizio"]:m["fine"]].replace("##", "")
        if not _rilevamento_modello_valido(testo, m["inizio"], m["fine"], val_clean, m["tipo"], m["score"]):
            continue
        overlaps_regex = any(
            not (m["fine"] <= r["inizio"] or m["inizio"] >= r["fine"])
            for r in merged_regex
        )
        if overlaps_regex:
            continue
        final_dets.append(m)

    for r in final_dets:
        r.pop("_had_hash", None)

    final_dets.sort(key=lambda x: x["inizio"])

    # 5. Completa nomi parziali su campi strutturati (es. "Emessa a: Francesca Romana Moretti")
    final_dets = _completa_campi_persona(testo, final_dets)

    # 6. Propaga valori gia' rilevati con alta confidenza su parole autonome identiche
    coperti = set()
    for d in final_dets:
        coperti.update(range(d["inizio"], d["fine"]))

    valori_noti: Dict[str, Dict[str, Any]] = {}
    for d in final_dets:
        if d["tipo"].upper() not in _TIPI_PROPAGABILI:
            continue
        if d.get("fonte") != "regex" and float(d.get("score", 0.0)) < 0.75:
            continue
        v_clean = d["valore"].strip()
        if len(v_clean) >= 3 and v_clean.lower() not in valori_noti:
            valori_noti[v_clean.lower()] = d

    aggiunti: List[Dict[str, Any]] = []
    for norm_v, ref_d in valori_noti.items():
        val_orig = ref_d["valore"].strip()
        pat = re.compile(r"(?<![\w\-])" + re.escape(val_orig) + r"(?![\w\-])", re.IGNORECASE)
        for m in pat.finditer(testo):
            s, e = m.start(), m.end()
            if not (set(range(s, e)) & coperti):
                coperti.update(range(s, e))
                aggiunti.append({
                    "tipo": ref_d["tipo"],
                    "valore": testo[s:e],
                    "inizio": s,
                    "fine": e,
                    "fonte": ref_d["fonte"],
                    "score": ref_d["score"],
                })

    if aggiunti:
        final_dets.extend(aggiunti)
        final_dets.sort(key=lambda x: x["inizio"])

    return final_dets


# ---------------------------------------------------------------------------
# Anonimizzazione reversibile & De-anonimizzazione
# ---------------------------------------------------------------------------

def applica_anonimizzazione(
    testo: str,
    rilevamenti: List[Dict[str, Any]],
    mappatura_esistente: Dict[str, str] | None = None,
    esclusi_indices: List[int] | None = None,
) -> Tuple[str, Dict[str, str], List[Dict[str, Any]]]:
    """
    Sostituisce i rilevamenti non esclusi con segnaposto numerati reversibili:
      - Ogni valore distinto riceve [TIPO_1], [TIPO_2], ecc.
      - Lo stesso valore (case-insensitive, trim spazi ai bordi) riceve SEMPRE lo stesso segnaposto.
      - Sostituzione eseguita dagli offset piu' alti verso i piu' bassi.
    """
    mappatura: Dict[str, str] = dict(mappatura_esistente) if mappatura_esistente else {}
    esclusi_set = set(esclusi_indices or [])

    val_to_placeholder: Dict[str, str] = {}
    contatori_tipo: Dict[str, int] = {}

    for ph, orig_val in mappatura.items():
        m = re.match(r"^\[([A-Z0-9_]+)_(\d+)\]$", ph.strip())
        if m:
            t_name = m.group(1)
            idx_num = int(m.group(2))
            contatori_tipo[t_name] = max(contatori_tipo.get(t_name, 0), idx_num)
        norm_v = orig_val.strip().lower()
        if norm_v not in val_to_placeholder:
            val_to_placeholder[norm_v] = ph

    dets_ordinati = sorted(enumerate(rilevamenti), key=lambda pair: pair[1]["inizio"])
    arricchiti: List[Dict[str, Any]] = []

    for idx_orig, d in dets_ordinati:
        item = dict(d)
        item["id_rilevamento"] = idx_orig
        item["escluso"] = idx_orig in esclusi_set
        val_originale = testo[item["inizio"]:item["fine"]]
        item["valore"] = val_originale
        norm_v = val_originale.strip().lower()

        if item["escluso"]:
            item["segnaposto"] = val_to_placeholder.get(norm_v, None)
            arricchiti.append(item)
            continue

        if norm_v in val_to_placeholder:
            ph = val_to_placeholder[norm_v]
        else:
            tipo_clean = re.sub(r"[^A-Z0-9_]", "_", str(item["tipo"]).upper().strip())
            prossimo = contatori_tipo.get(tipo_clean, 0) + 1
            contatori_tipo[tipo_clean] = prossimo
            ph = f"[{tipo_clean}_{prossimo}]"
            val_to_placeholder[norm_v] = ph
            mappatura[ph] = val_originale.strip() if val_originale.strip() else val_originale

        item["segnaposto"] = ph
        arricchiti.append(item)

    out = testo
    for item in sorted(arricchiti, key=lambda x: -x["inizio"]):
        if item["escluso"] or not item.get("segnaposto"):
            continue
        out = out[:item["inizio"]] + item["segnaposto"] + out[item["fine"]:]

    return out, mappatura, arricchiti


def deanonimizza_testo(
    testo_con_segnaposto: str,
    mappatura: Dict[str, str],
) -> Dict[str, Any]:
    """
    Ripristina i valori originali al posto dei segnaposto.
    - Tollera differenze di maiuscole/minuscole e spazi dentro le parentesi quadre.
    - Segnala segnaposto sconosciuti e segnaposto mancanti.
    """
    def _canon_token(tok: str) -> str:
        interno = tok.strip()
        if interno.startswith("[") and interno.endswith("]"):
            interno = interno[1:-1]
        interno = re.sub(r"[\s\-_]+", "_", interno.strip()).upper()
        return interno

    lookup: Dict[str, Tuple[str, str]] = {}
    for k, v in mappatura.items():
        lookup[_canon_token(k)] = (k, v)

    usati_canon = set()
    sconosciuti: List[str] = []

    pattern = re.compile(r"\[\s*([A-Za-z][A-Za-z0-9_\s\-]*?[_\s\-]\d+)\s*\]")

    def _replacer(match: re.Match) -> str:
        raw_tok = match.group(0)
        c_key = _canon_token(raw_tok)
        if c_key in lookup:
            usati_canon.add(c_key)
            return lookup[c_key][1]
        else:
            if raw_tok not in sconosciuti:
                sconosciuti.append(raw_tok)
            return raw_tok

    testo_ripristinato = pattern.sub(_replacer, testo_con_segnaposto)

    mancanti = [
        orig_k for c_key, (orig_k, _) in lookup.items()
        if c_key not in usati_canon
    ]

    return {
        "testo_ripristinato": testo_ripristinato,
        "segnaposto_sconosciuti": sconosciuti,
        "segnaposto_mancanti": mancanti,
        "sostituzioni_effettuate": len(usati_canon),
    }
