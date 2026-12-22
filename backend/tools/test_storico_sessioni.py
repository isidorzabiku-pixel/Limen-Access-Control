# Limen — open-source access control
# Copyright (C) 2026 Isidor Zabiku
# SPDX-License-Identifier: AGPL-3.0-only
"""
Prova del master vero (FastAPI) su un database temporaneo: i passaggi non cambiano nome quando si eliminano persone e
varchi, le sessioni si chiudono quando cambia la password, i comandi ai varchi non sono mai uguali.
Serve l'ambiente del backend piu' httpx (pip install "httpx<0.28"). Da backend/:

    python3 tools/test_storico_sessioni.py

Non apre porte e non manda pacchetti.
"""
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

CARTELLA = tempfile.mkdtemp(prefix="limen-test-")
os.environ["LIMEN_DATA"] = CARTELLA
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from database import SessionLocal, engine  # noqa: E402
from models import EsitoEvento, Evento, InvitoBle, Persona, RichiestaAbbinamentoBle, User, Varco  # noqa: E402
from services import udp_agent  # noqa: E402

inviati = []


class _Socket:
    def sendto(self, dati, _dest):
        inviati.append(dati)


udp_agent._socket_invio = lambda: _Socket()
casi = 0


def ok(cond, cosa):
    global casi
    casi += 1
    print(("  ok        " if cond else "  SBAGLIATO ") + cosa)
    if not cond:
        sys.exit(1)


def entra(utente, password):
    c = TestClient(main.app, follow_redirects=False)
    ok(c.post("/login", data={"username": utente, "password": password}).status_code == 303, f"login di {utente}")
    return c


def dentro(c):
    return c.get("/persone").status_code == 200


def nuovo(oggetto):
    with SessionLocal() as db:
        db.add(oggetto)
        db.commit()
        return oggetto.id


def righe(c, q=""):
    r = c.get("/monitoraggio/righe" + q)
    ok(r.status_code == 200, "Monitoraggio risponde")
    return r.text


admin = entra("admin", "admin")

print("Persone eliminate")
varco = nuovo(Varco(nome="Portone", api_key="k1", ip_address="10.0.0.1"))
anna = nuovo(Persona(nome="Anna", cognome="Vecchia"))
passaggio = nuovo(Evento(varco_id=varco, persona_id=anna, media_codice="AA11", esito=EsitoEvento.negato_fuori_fascia, allarme=True))
nuovo(InvitoBle(persona_id=anna, hash_codice="h", scade_il=datetime.utcnow() + timedelta(minutes=10)))
nuovo(RichiestaAbbinamentoBle(persona_id=anna, impronta="T", chiave_pubblica="", esito="approvata"))
admin.post(f"/persone/{anna}/delete")
bruno = nuovo(Persona(nome="Bruno", cognome="Nuovo"))
ok(bruno == anna, "la persona nuova prende davvero lo stesso numero (il caso da coprire)")
h = righe(admin)
ok("Anna Vecchia" in h and "Bruno Nuovo" not in h, "il passaggio resta di Anna")
ok("Anna Vecchia" in righe(admin, "?q=vecchia"), "si trova cercando il suo nome")
ok("Anna Vecchia" in admin.get("/monitoraggio/export.csv").text, "il nome e' nel CSV")
ok("Anna Vecchia" in admin.get("/alert").text and "Anna Vecchia" in admin.get("/").text, "anche in Alert e Dashboard")
d = admin.get(f"/eventi/{passaggio}/perche")
ok(d.status_code == 200 and "Anna Vecchia" in d.text and "Bruno" not in d.text, "il dettaglio lo spiega senza confonderla")
with SessionLocal() as db:
    ok(db.query(InvitoBle).count() == 0 and db.query(RichiestaAbbinamentoBle).count() == 0, "inviti e abbinamenti di Anna eliminati")
for via, dati in (("/visitatori/elimina-scaduti", None), ("/persone/selezione/elimina", True)):
    pid = nuovo(Persona(nome="Carlo", cognome="Scaduto", ospite=dati is None, valido_a=datetime.utcnow() - timedelta(days=1)))
    nuovo(Evento(varco_id=varco, persona_id=pid, esito=EsitoEvento.concesso))
    percorso = [r.path for r in main.app.routes if getattr(r, "endpoint", None)
                and r.endpoint.__name__ == ("elimina_visitatori_scaduti" if dati is None else "selezione_elimina")][0]
    admin.post(percorso, data={"persona_ids": str(pid)})
    with SessionLocal() as db:
        ok(db.get(Persona, pid) is None, f"eliminata da {percorso}")
        ok(db.query(Evento).filter(Evento.persona_id == pid).count() == 0
           and db.query(Evento).filter(Evento.persona_nome == "Carlo Scaduto").count() > 0, "il nome resta nel passaggio")

print("Varchi eliminati")
admin.post(f"/varchi/{varco}/elimina")
admin.post("/varchi", data={"nome": "Cancello", "varco_id": str(varco), "ip_address": "10.0.0.2"})
with SessionLocal() as db:
    ok(db.get(Varco, varco).nome == "Cancello", "il varco nuovo ha lo stesso numero")
h = righe(admin)
ok("Portone" in h and "Cancello" not in h, "i passaggi restano del varco eliminato")
ok("Portone" not in righe(admin, f"?varco={varco}"), "il filtro sul varco nuovo non li mostra")
nuovo(Evento(varco_id=varco, media_codice="BB", esito=EsitoEvento.concesso))
ok("Cancello" in righe(admin, f"?varco={varco}"), "mostra invece i suoi")
admin.post(f"/varchi/{varco}/elimina")
h = righe(admin)
ok("Portone" in h and "Cancello" in h, "eliminato anche il secondo, ognuno tiene il suo nome")

print("Passaggi rimasti senza persona da una versione precedente")
con = sqlite3.connect(os.path.join(CARTELLA, os.path.basename(engine.url.database)))
con.execute("INSERT INTO eventi (timestamp, varco_id, persona_id, esito, allarme) VALUES ('2026-01-01 10:00:00', 900, 901, 'concesso', 0)")
con.commit()
main._stacca_passaggi_orfani()
ok(con.execute("SELECT persona_id, varco_nome FROM eventi WHERE varco_id = 900").fetchone() == (None, "#900"), "staccati dal numero")
con.close()

print("Sessioni")
altra = entra("admin", "admin")
admin.post("/sistema/password", data={"password_attuale": "admin", "nuova_password": "nuovapass1", "conferma_password": "nuovapass1"})
ok(dentro(admin), "chi cambia la password resta dentro")
ok(not dentro(altra), "le sue altre sessioni si chiudono")
admin.post("/sistema/utenti", data={"username": "mario", "password": "password1"})
mario = entra("mario", "password1")
with SessionLocal() as db:
    uid = db.query(User).filter_by(username="mario").one().id
    io = db.query(User).filter_by(username="admin").one().id
admin.post(f"/sistema/utenti/{uid}/password", data={"nuova_password": "password2"})
ok(not dentro(mario), "la password reimpostata dall'admin chiude la sessione di mario")
mario = entra("mario", "password2")
admin.post(f"/sistema/utenti/{uid}/delete")
admin.post("/sistema/utenti", data={"username": "capo", "password": "password3", "is_admin": "1"})
with SessionLocal() as db:
    ok(db.query(User).filter_by(username="capo").one().id == uid, "l'utente nuovo prende lo stesso numero (il caso da coprire)")
ok(not dentro(mario), "mario, eliminato, non entra al posto di capo")
admin.post(f"/sistema/utenti/{io}/password", data={"nuova_password": "nuovapass2"})
ok(dentro(admin), "l'admin che reimposta la propria resta dentro")

print("Comandi ai varchi")
v = Varco(id=5, nome="X", api_key="ab" * 32, ip_address="10.0.0.5", apertura_durata_sec=3)
inviati.clear()
for _ in range(5):
    udp_agent.invia_apri(v)
    udp_agent.invia_comando_uscita(v, 0, "i")
ok(len(set(inviati)) == 10, "due comandi non sono mai uguali, nemmeno nello stesso secondo")

print(f"storico e sessioni: {casi} casi ok")
