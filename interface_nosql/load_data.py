"""
Charge la dataset dans Meilisearch et Fuseki (a lancer une fois, apres `docker compose up -d`).

Usage :  python load_data.py [chemin/global_emissions.json] [chemin/global_emissions.ttl]
Par defaut, cherche les fichiers dans ./data puis ../data.
Memes variables d'environnement que app.py.
"""
import os
import sys
import time

import requests

MEILI_URL = os.getenv("MEILI_URL", "http://localhost:7700").rstrip("/")
MEILI_KEY = os.getenv("MEILI_KEY", "devMasterKeyChangeMe123")
MEILI_INDEX = os.getenv("MEILI_INDEX", "") or "emissions"
FUSEKI_URL = os.getenv("FUSEKI_URL", "http://localhost:3030/nosql_projet_othmane_abdullah").rstrip("/")
FUSEKI_USER = os.getenv("FUSEKI_USER", "admin")
FUSEKI_PASS = os.getenv("FUSEKI_PASS", "admin")


def find(name, given):
    if given:
        return given
    for base in ("data", "../data"):
        p = os.path.join(base, name)
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return p
    sys.exit(f"Fichier introuvable : {name} (passez son chemin en argument).")


def meili_load(path):
    h = {"Authorization": f"Bearer {MEILI_KEY}"}
    with open(path, "rb") as f:
        body = f.read()
    r = requests.post(f"{MEILI_URL}/indexes/{MEILI_INDEX}/documents", params={"primaryKey": "doc_id"},
                      headers={**h, "Content-Type": "application/json"}, data=body, timeout=120)
    r.raise_for_status()
    uid = r.json()["taskUid"]
    print(f"Meilisearch : tache {uid} envoyee, indexation en cours...")
    for _ in range(300):
        t = requests.get(f"{MEILI_URL}/tasks/{uid}", headers=h, timeout=20).json()
        if t["status"] in ("succeeded", "failed", "canceled"):
            if t["status"] != "succeeded":
                sys.exit(f"Meilisearch : echec ({t.get('error')})")
            break
        time.sleep(0.5)
    n = requests.get(f"{MEILI_URL}/indexes/{MEILI_INDEX}/stats", headers=h, timeout=20).json()["numberOfDocuments"]
    print(f"Meilisearch : OK, index '{MEILI_INDEX}' = {n} documents.")


def fuseki_load(path):
    root, name = FUSEKI_URL.rsplit("/", 1)
    auth = (FUSEKI_USER, FUSEKI_PASS)
    r = requests.post(f"{root}/$/datasets", data={"dbName": name, "dbType": "tdb2"}, auth=auth, timeout=30)
    if r.status_code in (200, 201):
        print(f"Fuseki : dataset '{name}' cree.")
    elif r.status_code == 409:
        print(f"Fuseki : dataset '{name}' deja present.")
    else:
        sys.exit(f"Fuseki : creation du dataset impossible (HTTP {r.status_code}) {r.text[:200]}")
    with open(path, "rb") as f:
        body = f.read()
    r = requests.post(f"{FUSEKI_URL}/data", data=body, headers={"Content-Type": "text/turtle"}, auth=auth, timeout=120)
    if r.status_code >= 400:
        sys.exit(f"Fuseki : chargement impossible (HTTP {r.status_code}) {r.text[:200]}")
    q = requests.post(f"{FUSEKI_URL}/query", data={"query": "SELECT (COUNT(*) AS ?n) WHERE { ?s a ?t }"},
                      headers={"Accept": "application/sparql-results+json"}, timeout=30).json()
    print(f"Fuseki : OK, {q['results']['bindings'][0]['n']['value']} enregistrements RDF.")


if __name__ == "__main__":
    js = find("global_emissions.json", sys.argv[1] if len(sys.argv) > 1 else None)
    ttl = find("global_emissions.ttl", sys.argv[2] if len(sys.argv) > 2 else None)
    try:
        meili_load(js)
        fuseki_load(ttl)
    except requests.ConnectionError as e:
        sys.exit(f"Service injoignable : {e}\nLes conteneurs sont-ils demarres ? (docker compose up -d)")
