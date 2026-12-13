"""
Interface CRUD pour le projet NoSQL : Meilisearch (document / recherche) + Apache Jena Fuseki (graphe RDF).
Dataset : emissions mondiales (global_emissions.json / global_emissions.ttl).

Lancement :  python app.py   puis ouvrir http://localhost:5000
Configuration par variables d'environnement (valeurs par defaut = docker-compose.yml du projet).
"""
import copy
import os
import re
import time

import requests
from flask import Flask, jsonify, render_template, request

MEILI_URL = os.getenv("MEILI_URL", "http://localhost:7700").rstrip("/")
MEILI_KEY = os.getenv("MEILI_KEY", "devMasterKeyChangeMe123")
MEILI_INDEX = os.getenv("MEILI_INDEX", "")  # vide = detection automatique du premier index
FUSEKI_URL = os.getenv("FUSEKI_URL", "http://localhost:3030/nosql_projet_othmane_abdullah").rstrip("/")
FUSEKI_USER = os.getenv("FUSEKI_USER", "admin")
FUSEKI_PASS = os.getenv("FUSEKI_PASS", "admin")
TIMEOUT = 20

EX = "http://example.org/emissions/"
PREFIX = f"PREFIX ex: <{EX}>\nPREFIX xsd: <http://www.w3.org/2001/XMLSchema#>\n"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")

app = Flask(__name__)
_state = {"index": MEILI_INDEX or None, "settings_ok": False}


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


@app.errorhandler(ApiError)
def handle_api_error(e):
    return jsonify({"error": e.message}), e.status


@app.errorhandler(requests.RequestException)
def handle_net_error(e):
    return jsonify({"error": f"Service injoignable ou erreur reseau : {e}"}), 502


# ----------------------------------------------------------------------------
# Utilitaires
# ----------------------------------------------------------------------------
def clean_id(value):
    value = str(value or "").strip()
    if not ID_RE.match(value):
        raise ApiError("doc_id invalide (lettres, chiffres, _ et - uniquement, 20 caracteres max).")
    return value


def to_num(value, name, integer=False, required=False):
    if value is None or str(value).strip() == "":
        if required:
            raise ApiError(f"Champ obligatoire : {name}.")
        return None
    try:
        return int(float(value)) if integer else float(value)
    except ValueError:
        raise ApiError(f"Valeur numerique invalide pour {name}.")


def sparql_str(value):
    """Litteral SPARQL texte, echappe (evite l'injection)."""
    s = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r")
    return f'"{s}"'


def deep_merge(base, patch):
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# ----------------------------------------------------------------------------
# Meilisearch
# ----------------------------------------------------------------------------
def meili(method, path, **kw):
    headers = {"Authorization": f"Bearer {MEILI_KEY}"}
    r = requests.request(method, MEILI_URL + path, headers=headers, timeout=TIMEOUT, **kw)
    if r.status_code >= 400:
        try:
            msg = r.json().get("message", r.text)
        except ValueError:
            msg = r.text
        raise ApiError(f"Meilisearch : {msg}", r.status_code if r.status_code < 500 else 502)
    return r.json() if r.content else {}


def meili_wait(task_uid, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        t = meili("GET", f"/tasks/{task_uid}")
        if t["status"] in ("succeeded", "failed", "canceled"):
            if t["status"] != "succeeded":
                raise ApiError(f"Meilisearch : tache {t['status']} ({t.get('error', {}).get('message', '')})")
            return t
        time.sleep(0.2)
    raise ApiError("Meilisearch : delai depasse pendant l'indexation.", 504)


def meili_index():
    if not _state["index"]:
        res = meili("GET", "/indexes", params={"limit": 1})
        if not res.get("results"):
            raise ApiError("Aucun index Meilisearch trouve. Chargez d'abord global_emissions.json (voir README).", 404)
        _state["index"] = res["results"][0]["uid"]
    idx = _state["index"]
    if not _state["settings_ok"]:
        # Les filtres exigent des attributs declares filtrables.
        task = meili("PATCH", f"/indexes/{idx}/settings", json={
            "filterableAttributes": ["Year", "Country.Name", "Country.Code"],
            "sortableAttributes": ["Year", "Country.Name", "doc_id"],
        })
        meili_wait(task["taskUid"])
        _state["settings_ok"] = True
    return idx


def build_meili_doc(data, partial=False):
    """Construit (ou, pour une modification, un morceau de) document imbrique comme dans le JSON d'origine."""
    doc = {}
    year = to_num(data.get("year"), "Year", integer=True, required=not partial)
    if year is not None:
        doc["Year"] = year
    country = {}
    if str(data.get("country", "")).strip():
        country["Name"] = str(data["country"]).strip()
    elif not partial:
        raise ApiError("Champ obligatoire : pays.")
    if str(data.get("code", "")).strip():
        country["Code"] = str(data["code"]).strip().upper()[:3]
    for key, label, integer in (("gdp", "GDP", False), ("population", "Population", True)):
        v = to_num(data.get(key), label, integer=integer)
        if v is not None:
            country["GDP" if key == "gdp" else "Population"] = v
    if country:
        doc["Country"] = country
    prod, co2 = {}, {}
    for key, label in (("ch4", "CH4"), ("n2o", "N2O")):
        v = to_num(data.get(key), label)
        if v is not None:
            prod[label] = v
    v = to_num(data.get("co2"), "CO2 total", required=not partial)
    if v is not None:
        co2["Total"] = v
    if co2:
        prod["CO2"] = co2
    if prod:
        doc["Emissions"] = {"Production": prod}
    return doc


def meili_get(doc_id):
    idx = meili_index()
    r = requests.get(f"{MEILI_URL}/indexes/{idx}/documents/{doc_id}",
                     headers={"Authorization": f"Bearer {MEILI_KEY}"}, timeout=TIMEOUT)
    if r.status_code == 404:
        return None
    if r.status_code >= 400:
        raise ApiError(f"Meilisearch : {r.text}", 502)
    return r.json()


def meili_insert(doc_id, data):
    idx = meili_index()
    if meili_get(doc_id):
        raise ApiError(f"Meilisearch : le doc_id {doc_id} existe deja.", 409)
    doc = {"doc_id": doc_id, **build_meili_doc(data)}
    task = meili("POST", f"/indexes/{idx}/documents", params={"primaryKey": "doc_id"}, json=[doc])
    meili_wait(task["taskUid"])
    return doc


def meili_update(doc_id, data):
    idx = meili_index()
    current = meili_get(doc_id)
    if not current:
        raise ApiError(f"Meilisearch : doc_id {doc_id} introuvable.", 404)
    doc = deep_merge(current, build_meili_doc(data, partial=True))
    task = meili("POST", f"/indexes/{idx}/documents", json=[doc])  # meme doc_id = remplacement
    meili_wait(task["taskUid"])
    return doc


def meili_delete(doc_id):
    idx = meili_index()
    if not meili_get(doc_id):
        raise ApiError(f"Meilisearch : doc_id {doc_id} introuvable.", 404)
    task = meili("DELETE", f"/indexes/{idx}/documents/{doc_id}")
    meili_wait(task["taskUid"])


# ----------------------------------------------------------------------------
# Fuseki
# ----------------------------------------------------------------------------
def fuseki_msg(r):
    hint = ""
    if r.status_code == 404:
        hint = " (dataset introuvable : verifiez FUSEKI_URL ou lancez python load_data.py)"
    elif r.status_code in (401, 403):
        hint = " (identifiants refuses : verifiez FUSEKI_USER / FUSEKI_PASS)"
    return f"Fuseki : HTTP {r.status_code}{hint} {r.text.strip()[:200]}".strip()


def sparql_select(query):
    r = requests.post(FUSEKI_URL + "/query", data={"query": PREFIX + query},
                      headers={"Accept": "application/sparql-results+json"}, timeout=TIMEOUT)
    if r.status_code >= 400:
        raise ApiError(fuseki_msg(r), 502)
    return r.json()["results"]["bindings"]


def sparql_update(update):
    r = requests.post(FUSEKI_URL + "/update", data={"update": PREFIX + update},
                      auth=(FUSEKI_USER, FUSEKI_PASS), timeout=TIMEOUT)
    if r.status_code >= 400:
        raise ApiError(fuseki_msg(r), 502)


def val(row, key):
    return row[key]["value"] if key in row else None


def fuseki_exists(doc_id):
    return bool(sparql_select(f"SELECT ?r WHERE {{ ?r ex:docId {sparql_str(doc_id)} }} LIMIT 1"))


def fuseki_insert(doc_id, data):
    if fuseki_exists(doc_id):
        raise ApiError(f"Fuseki : le doc_id {doc_id} existe deja.", 409)
    country = str(data.get("country", "")).strip()
    if not country:
        raise ApiError("Champ obligatoire : pays.")
    year = to_num(data.get("year"), "Year", integer=True, required=True)
    co2 = to_num(data.get("co2"), "CO2 total", required=True)
    sparql_update(
        f"INSERT DATA {{ ex:rec_{doc_id} a ex:EmissionRecord ; ex:docId {sparql_str(doc_id)} ; "
        f"ex:country {sparql_str(country)} ; ex:year \"{year}\"^^xsd:integer ; "
        f"ex:co2Total \"{co2}\"^^xsd:double . }}")


def fuseki_update(doc_id, data):
    if not fuseki_exists(doc_id):
        raise ApiError(f"Fuseki : doc_id {doc_id} introuvable.", 404)
    parts = []
    where = f"?r ex:docId {sparql_str(doc_id)} . OPTIONAL {{ ?r ex:%s ?old }}"
    changes = []
    if str(data.get("country", "")).strip():
        changes.append(("country", sparql_str(str(data["country"]).strip())))
    year = to_num(data.get("year"), "Year", integer=True)
    if year is not None:
        changes.append(("year", f'"{year}"^^xsd:integer'))
    co2 = to_num(data.get("co2"), "CO2 total")
    if co2 is not None:
        changes.append(("co2Total", f'"{co2}"^^xsd:double'))
    if not changes:
        raise ApiError("Fuseki : aucun champ a modifier (pays, annee ou CO2 total).")
    for prop, literal in changes:
        parts.append(f"DELETE {{ ?r ex:{prop} ?old }} INSERT {{ ?r ex:{prop} {literal} }} WHERE {{ {where % prop} }}")
    sparql_update(" ;\n".join(parts))


def fuseki_delete(doc_id):
    if not fuseki_exists(doc_id):
        raise ApiError(f"Fuseki : doc_id {doc_id} introuvable.", 404)
    sparql_update(f"DELETE WHERE {{ ?r ex:docId {sparql_str(doc_id)} ; ?p ?o }}")


def next_doc_id():
    best = 0
    try:
        rows = sparql_select("SELECT (MAX(xsd:integer(?d)) AS ?m) WHERE { ?r ex:docId ?d }")
        if rows and val(rows[0], "m"):
            best = max(best, int(float(val(rows[0], "m"))))
    except (ApiError, requests.RequestException):
        pass
    try:
        idx = meili_index()
        hits = meili("POST", f"/indexes/{idx}/search", json={"q": "", "limit": 1, "sort": ["doc_id:desc"]})["hits"]
        if hits and str(hits[0]["doc_id"]).isdigit():
            best = max(best, int(hits[0]["doc_id"]))
    except (ApiError, requests.RequestException):
        pass
    return f"{best + 1:04d}"


# ----------------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------------
@app.get("/")
def home():
    return render_template("index.html")


@app.get("/api/status")
def status():
    out = {"meilisearch": None, "fuseki": None}
    try:
        idx = meili_index()
        stats = meili("GET", f"/indexes/{idx}/stats")
        out["meilisearch"] = {"index": idx, "documents": stats["numberOfDocuments"]}
    except (ApiError, requests.RequestException) as e:
        out["meilisearch"] = {"error": getattr(e, "message", str(e))}
    try:
        rows = sparql_select("SELECT (COUNT(?r) AS ?n) WHERE { ?r a ex:EmissionRecord }")
        out["fuseki"] = {"records": int(val(rows[0], "n"))}
    except (ApiError, requests.RequestException) as e:
        out["fuseki"] = {"error": getattr(e, "message", str(e))}
    return jsonify(out)


@app.get("/api/next-id")
def api_next_id():
    return jsonify({"doc_id": next_doc_id()})


# ---- Meilisearch -----------------------------------------------------------
@app.get("/api/meili/search")
def meili_search():
    idx = meili_index()
    filters = []
    country = request.args.get("country", "").strip()
    if country:
        filters.append(f"Country.Name = {sparql_str(country)}")
    y1, y2 = request.args.get("year_min", "").strip(), request.args.get("year_max", "").strip()
    if y1:
        filters.append(f"Year >= {to_num(y1, 'annee min', integer=True)}")
    if y2:
        filters.append(f"Year <= {to_num(y2, 'annee max', integer=True)}")
    body = {"q": request.args.get("q", ""), "limit": min(int(request.args.get("limit", 20)), 100),
            "offset": int(request.args.get("offset", 0)), "sort": ["Country.Name:asc", "Year:asc"]}
    if filters:
        body["filter"] = filters
    res = meili("POST", f"/indexes/{idx}/search", json=body)
    return jsonify({"hits": res["hits"], "total": res.get("estimatedTotalHits", len(res["hits"])),
                    "time_ms": res.get("processingTimeMs")})


@app.get("/api/meili/countries")
def meili_countries():
    idx = meili_index()
    res = meili("POST", f"/indexes/{idx}/search", json={"q": "", "limit": 0, "facets": ["Country.Name"]})
    names = sorted(res.get("facetDistribution", {}).get("Country.Name", {}).keys())
    return jsonify(names)


# ---- Fuseki ----------------------------------------------------------------
@app.get("/api/fuseki/records")
def fuseki_records():
    country = request.args.get("country", "").strip()
    year = request.args.get("year", "").strip()
    limit = min(int(request.args.get("limit", 20)), 100)
    offset = int(request.args.get("offset", 0))
    flt = []
    if country:
        flt.append(f"FILTER(CONTAINS(LCASE(?country), LCASE({sparql_str(country)})))")
    if year:
        flt.append(f"FILTER(?year = {to_num(year, 'annee', integer=True)})")
    q = (f"SELECT ?id ?country ?year ?co2 WHERE {{ ?r a ex:EmissionRecord ; ex:docId ?id ; ex:country ?country ; "
         f"ex:year ?year ; ex:co2Total ?co2 . {' '.join(flt)} }} ORDER BY ?id LIMIT {limit} OFFSET {offset}")
    rows = sparql_select(q)
    return jsonify([{"doc_id": val(r, "id"), "country": val(r, "country"), "year": int(val(r, "year")),
                     "co2": float(val(r, "co2"))} for r in rows])


@app.get("/api/fuseki/top")
def fuseki_top():
    n = min(int(request.args.get("n", 10)), 50)
    mode = request.args.get("mode", "avg")
    agg = "SUM" if mode == "sum" else "AVG"
    rows = sparql_select(
        f"SELECT ?country ({agg}(?co2) AS ?v) (COUNT(?r) AS ?n) WHERE {{ ?r a ex:EmissionRecord ; "
        f"ex:country ?country ; ex:co2Total ?co2 }} GROUP BY ?country ORDER BY DESC(?v) LIMIT {n}")
    return jsonify([{"country": val(r, "country"), "value": float(val(r, "v")), "n": int(val(r, "n"))}
                    for r in rows])


@app.get("/api/fuseki/series")
def fuseki_series():
    country = request.args.get("country", "").strip()
    if not country:
        raise ApiError("Parametre country requis.")
    rows = sparql_select(
        f"SELECT ?year ?co2 WHERE {{ ?r ex:country {sparql_str(country)} ; ex:year ?year ; ex:co2Total ?co2 }} "
        f"ORDER BY ?year")
    return jsonify([{"year": int(val(r, "year")), "co2": float(val(r, "co2"))} for r in rows])


# ---- CRUD combine (Meilisearch et/ou Fuseki) -------------------------------
def targets(data):
    t = data.get("targets") or ["meili", "fuseki"]
    t = [x for x in t if x in ("meili", "fuseki")]
    if not t:
        raise ApiError("Choisissez au moins une base (Meilisearch et/ou Fuseki).")
    return t


@app.post("/api/record")
def create_record():
    data = request.get_json(force=True)
    doc_id = clean_id(data.get("doc_id")) if str(data.get("doc_id", "")).strip() else next_doc_id()
    done = []
    for t in targets(data):
        (meili_insert if t == "meili" else fuseki_insert)(doc_id, data)
        done.append(t)
    return jsonify({"ok": True, "doc_id": doc_id, "done": done}), 201


@app.put("/api/record/<doc_id>")
def update_record(doc_id):
    data = request.get_json(force=True)
    doc_id = clean_id(doc_id)
    done = []
    for t in targets(data):
        (meili_update if t == "meili" else fuseki_update)(doc_id, data)
        done.append(t)
    return jsonify({"ok": True, "doc_id": doc_id, "done": done})


@app.delete("/api/record/<doc_id>")
def delete_record(doc_id):
    doc_id = clean_id(doc_id)
    t = [x for x in request.args.get("targets", "meili,fuseki").split(",") if x in ("meili", "fuseki")]
    if not t:
        raise ApiError("Choisissez au moins une base.")
    done = []
    for x in t:
        (meili_delete if x == "meili" else fuseki_delete)(doc_id)
        done.append(x)
    return jsonify({"ok": True, "doc_id": doc_id, "done": done})


@app.get("/api/record/<doc_id>")
def get_record(doc_id):
    doc = meili_get(clean_id(doc_id))
    if not doc:
        raise ApiError("Introuvable dans Meilisearch.", 404)
    return jsonify(doc)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", 5000)), debug=False)
