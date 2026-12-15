# -*- coding: utf-8 -*-
"""
FASE 4.1 — Script di test del giro completo (testo -> anonimizza -> de-anonimizza == originale)
e verifica dei requisiti critici di post-processing e segnaposto reversibili.
"""
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.path.abspath(os.path.join(BASE_DIR, "..", "pii-italiano-v2"))
sys.path.insert(0, MODEL_DIR)

from pii_ibrido import PIIDetector
from engine import analizza_con_chunking, post_processa_rilevamenti, applica_anonimizzazione, deanonimizza_testo


def esegui_test():
    print("=== Caricamento modello PIIDetector ===")
    detector = PIIDetector(MODEL_DIR, device=-1)

    # Caso 1: Due persone diverse con vari dati strutturati
    testo_due_persone = (
        "Il contratto è stipulato tra Marco Rossi (CF RSSMRA85T10A562S, email marco.rossi@example.it, "
        "IBAN IT60X0542811101000000123456) e Giulia Bianchi (P.IVA 12345678903, tel 333 4567890)."
    )

    # Caso 2: Stessa persona nominata tre volte a distanza nel testo (anche con case diverso nei test di motore)
    testo_stessa_persona_3_volte = (
        "Ho parlato con Marco ieri mattina. Nel pomeriggio Marco ha confermato il bonifico "
        "all'IBAN IT60X0542811101000000123456, e infine Marco ha inviato la ricevuta a marco.rossi@example.it."
    )

    # Caso 3: Combinato complesso (due persone diverse + stessa persona ripetuta 3 volte)
    testo_combinato = (
        "Gentile Marco Rossi, ti confermo che Luca Verdi ha ricevuto la pratica. "
        "Marco dovrà firmare il modulo insieme a Luca Verdi entro venerdì, "
        "altrimenti Marco non potrà procedere."
    )

    casi = [
        ("Caso 1 — Due persone diverse", testo_due_persone),
        ("Caso 2 — Stessa persona nominata tre volte", testo_stessa_persona_3_volte),
        ("Caso 3 — Due persone + persona ripetuta tre volte", testo_combinato),
    ]

    for titolo, testo_orig in casi:
        print(f"\n--- {titolo} ---")
        raw_dets = detector.analizza(testo_orig)
        dets = post_processa_rilevamenti(testo_orig, raw_dets)
        testo_anon, mappatura, _ = applica_anonimizzazione(testo_orig, dets)
        esito_deanon = deanonimizza_testo(testo_anon, mappatura)
        testo_ripristinato = esito_deanon["testo_ripristinato"]

        print(f"Originale     : {testo_orig}")
        print(f"Anonimizzato  : {testo_anon}")
        print(f"Mappatura     : {mappatura}")
        print(f"Ripristinato  : {testo_ripristinato}")
        assert testo_ripristinato == testo_orig, (
            f"ERRORE roundtrip!\nAtteso:  {testo_orig}\nOttenuto:{testo_ripristinato}"
        )
        assert esito_deanon["segnaposto_sconosciuti"] == [], "Non devono esserci segnaposto sconosciuti"
        assert esito_deanon["segnaposto_mancanti"] == [], "Non devono esserci segnaposto mancanti"
        print("Esito         : OK (Round-trip ESATTO al 100%)")

    # Verifica specifica per Caso 2: "Marco" ripetuto 3 volte deve avere lo STESSO segnaposto tutte e 3 le volte
    raw_2 = detector.analizza(testo_stessa_persona_3_volte)
    dets_2 = post_processa_rilevamenti(testo_stessa_persona_3_volte, raw_2)
    anon_2, map_2, _ = applica_anonimizzazione(testo_stessa_persona_3_volte, dets_2)
    marco_phs = [k for k, v in map_2.items() if v.lower() == "marco"]
    assert len(marco_phs) == 1, f"'Marco' deve avere un solo segnaposto univoco, trovati: {marco_phs}"
    assert anon_2.count(marco_phs[0]) == 3, (
        f"Il segnaposto {marco_phs[0]} deve comparire 3 volte nel testo anonimizzato, trovato {anon_2.count(marco_phs[0])} volte"
    )
    print(f"\nVerifica ripetizione 3 volte: '{marco_phs[0]}' compare esattamente 3 volte -> OK")

    # Verifica post-processing bug noto (Palestrina = CITY:'Pale' + STATE:'##strina', scarto 1-2 char non regex, priorita' regex)
    testo_bug = "Abito a Palestrina in provincia di RM, CF RSSMRA85T10A562S."
    finti_raw = [
        {"tipo": "CITY", "valore": "Pale", "inizio": 8, "fine": 12, "fonte": "modello", "score": 0.91},
        {"tipo": "STATE", "valore": "##strina", "inizio": 12, "fine": 18, "fonte": "modello", "score": 0.88},
        {"tipo": "STATE", "valore": "RM", "inizio": 35, "fine": 37, "fonte": "modello", "score": 0.75},  # 2 char modello -> scartato
        {"tipo": "CODICE_FISCALE", "valore": "RSSMRA85T10A562S", "inizio": 42, "fine": 58, "fonte": "regex", "score": 1.0},
        {"tipo": "USERNAME", "valore": "RSSMRA85", "inizio": 42, "fine": 50, "fonte": "modello", "score": 0.99},  # sovrapposto a regex -> scartato
    ]
    puliti = post_processa_rilevamenti(testo_bug, finti_raw)
    valori_puliti = [(d["tipo"], d["valore"], d["fonte"]) for d in puliti]
    print(f"Verifica post-processing Palestrina/2char/regex: {valori_puliti}")
    assert any(d["valore"] == "Palestrina" for d in puliti), "Palestrina non unita correttamente!"
    assert not any(d["valore"] == "RM" for d in puliti), "Rilevamento modello di 2 caratteri non scartato!"
    assert not any(d["valore"] == "RSSMRA85" for d in puliti), "Sovrapposizione modello su regex non scartata!"

    # Verifica tolleranza case/spazi in de-anonimizzazione e avvisi
    ris_tolleranza = deanonimizza_testo(
        "Ciao [ firstname_1 ], il tuo codice è [IBAN 1] e un tag ignoto [CITY_99].",
        {"[FIRSTNAME_1]": "Marco", "[IBAN_1]": "IT60X0542811101000000123456", "[EMAIL_1]": "marco@example.it"},
    )
    assert "Ciao Marco, il tuo codice è IT60X0542811101000000123456" in ris_tolleranza["testo_ripristinato"]
    assert "[CITY_99]" in ris_tolleranza["segnaposto_sconosciuti"]
    assert "[EMAIL_1]" in ris_tolleranza["segnaposto_mancanti"]
    print("Verifica tolleranza case/spazi e avvisi segnaposto sconosciuti/mancanti -> OK")

    # Verifica caso reale WHOIS (date ISO, cognomi con subword sotto soglia, falsi positivi RegCode/REGISTER-REG, telefoni +39., indirizzi)
    testo_whois = (
        "Si comunica che in data 2026-11-13T21:25:06+01:00 per mezzo del Registrar REGISTER-REG "
        "e' stato registrato il nome a dominio tera-lab.it.\n\n"
        "All'esito della registrazione risulta:\n\n"
        "Registrante: Barbara Mannucci\n"
        "Indirizzo: viale grande muraglia - 00127 roma (RM)\n"
        "Nazione: IT\n"
        "Nazionalita': IT\n"
        "Telefono: +39.3886924177\n"
        "RegCode: MNNBBR82A55H501Z\n"
        "Email: m.cavallaridev@gmail.com\n"
        "EntityType: 1\n\n"
        "Il nome a dominio tera-lab.it e' stato posto nello stato [ok]."
    )
    raw_w = analizza_con_chunking(detector, testo_whois)
    dets_w = post_processa_rilevamenti(testo_whois, raw_w)
    anon_w, map_w, _ = applica_anonimizzazione(testo_whois, dets_w)
    deanon_w = deanonimizza_testo(anon_w, map_w)
    assert "202[" not in anon_w, f"Data ISO spezzata! {anon_w}"
    assert "REGISTER-REG" in anon_w, f"REGISTER-REG non deve essere alterato! {anon_w}"
    assert "RegCode:" in anon_w, f"RegCode non deve essere alterato! {anon_w}"
    assert "ucci" not in anon_w, f"Mannucci non deve restare spezzato in 'ucci'! {anon_w}"
    assert "+39.3886924177" not in anon_w, f"Telefono +39.3886924177 non anonimizzato! {anon_w}"
    assert "viale grande muraglia" not in anon_w, f"Indirizzo non anonimizzato! {anon_w}"
    assert deanon_w["testo_ripristinato"] == testo_whois, "Round-trip WHOIS fallito!"
    print("Verifica caso reale WHOIS (Mannucci, RegCode, +39., indirizzo, data ISO) -> OK")

    # Verifica documento TUTTO MAIUSCOLO
    testo_upper = (
        "ATTO DI NOTIFICA\n"
        "DESTINATARIO: GIUSEPPE VERDI\n"
        "CODICE FISCALE: VRDGPP75C12H501Y\n"
        "INDIRIZZO: CORSO VITTORIO EMANUELE 108, 00186 ROMA (RM)\n"
        "TELEFONO: 06/55443322 - EMAIL: GIUSEPPE.VERDI@LIBERO.IT\n"
        "IBAN: IT60 X054 2811 1010 0000 0012 3456"
    )
    dets_u = post_processa_rilevamenti(testo_upper, analizza_con_chunking(detector, testo_upper))
    anon_u, map_u, _ = applica_anonimizzazione(testo_upper, dets_u)
    assert "GIUSEPPE" not in anon_u and "VERDI" not in anon_u, f"Nome maiuscolo non rilevato: {anon_u}"
    assert "06/55443322" not in anon_u and "[PHONENUMBER_" in anon_u, f"Telefono 06/ non rilevato: {anon_u}"
    assert "IT60 X054" not in anon_u and "[IBAN_" in anon_u, f"IBAN spaziato non rilevato: {anon_u}"
    assert deanonimizza_testo(anon_u, map_u)["testo_ripristinato"] == testo_upper
    print("Verifica documento TUTTO MAIUSCOLO + telefono 06/ + IBAN spaziato -> OK")

    # Verifica documento LUNGO > 512 token (chunking)
    testo_lungo = (
        "Questo è un paragrafo legale introduttivo senza dati personali per testare documenti lunghi "
        "oltre il limite nativo di cinquecentododici token del modello transformer DistilBERT. "
    ) * 28 + "\n\nReferente finale: Avv. Lorenzo Pellegrini, P.IVA IT12345678903, tel 347-987-6543."
    dets_l = post_processa_rilevamenti(testo_lungo, analizza_con_chunking(detector, testo_lungo))
    anon_l, map_l, _ = applica_anonimizzazione(testo_lungo, dets_l)
    assert "Lorenzo" not in anon_l and "Pellegrini" not in anon_l, f"Entità oltre 512 token persa! {anon_l[-150:]}"
    assert "IT12345678903" not in anon_l, f"P.IVA con prefisso IT persa! {anon_l[-150:]}"
    assert "347-987-6543" not in anon_l, f"Cellulare con trattini perso! {anon_l[-150:]}"
    assert deanonimizza_testo(anon_l, map_l)["testo_ripristinato"] == testo_lungo
    print("Verifica documento LUNGO (>512 token) + P.IVA IT + cell 347-... -> OK")

    # Verifica documento SENZA PII pieno di trappole (0 falsi positivi!)
    testo_trappole = (
        "La riunione del consiglio di amministrazione si terrà lunedì prossimo alle ore 15:00.\n"
        "Il bilancio 2025 mostra un fatturato di 1.250.000 euro, in crescita del 12,5% rispetto al 2024.\n"
        "Il codice prodotto è PRD-998877, lotto 456789, versione 2.14.1.\n"
        "Tutti gli articoli del Regolamento Europeo 2016/679 (GDPR) sono stati rispettati."
    )
    dets_t = post_processa_rilevamenti(testo_trappole, analizza_con_chunking(detector, testo_trappole))
    assert len(dets_t) == 0, f"Trovati falsi positivi su testo senza PII: {dets_t}"
    print("Verifica 0 falsi positivi su testo con trappole (PRD-998877, lotto, 2016/679, v2.14.1) -> OK")

    # Verifica documenti d'identita', targhe, IP e campi persona composti
    testo_verbale = (
        "VERBALE N. 2026/00451\n"
        "Conducente: Matteo Dell'Acqua, patente n. U1A234567B, Carta d'identità CA12345AB, "
        "veicolo targato AB123CD, residente in Largo Argentina 7, Roma.\n"
        "IP 192.168.1.45 - Emessa a: Francesca Romana Moretti"
    )
    dets_v = post_processa_rilevamenti(testo_verbale, analizza_con_chunking(detector, testo_verbale))
    anon_v, map_v, _ = applica_anonimizzazione(testo_verbale, dets_v)
    assert "U1A234567B" not in anon_v and "CA12345AB" not in anon_v, f"Doc ID persi: {anon_v}"
    assert "AB123CD" not in anon_v, f"Targa persa: {anon_v}"
    assert "Largo Argentina 7, Roma" not in anon_v, f"Indirizzo perso: {anon_v}"
    assert "Francesca" not in anon_v and "Romana" not in anon_v and "Moretti" not in anon_v, f"Nome composto perso: {anon_v}"
    assert "2026/00451" in anon_v, f"Numero verbale 2026/00451 non deve essere alterato: {anon_v}"
    assert deanonimizza_testo(anon_v, map_v)["testo_ripristinato"] == testo_verbale
    print("Verifica verbale (patente, CIE, targa, IP, indirizzo, nome composto) -> OK")

    print("\n=== TUTTI I TEST SUPERATI CON SUCCESSO ===")


if __name__ == "__main__":
    esegui_test()
