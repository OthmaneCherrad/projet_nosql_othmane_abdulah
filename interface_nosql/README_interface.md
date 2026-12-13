# Interface CRUD (Tâche 4) : Flask

Interface web pour manipuler les deux bases du projet sur la dataset des émissions mondiales :
- **Meilisearch** (document / recherche) : documents JSON complets, clé primaire `doc_id`.
- **Apache Jena Fuseki** (graphe RDF) : triplets `ex:rec_XXXX` avec `ex:docId`, `ex:country`, `ex:year`, `ex:co2Total`.

## Lancement

```bash
# 1. Démarrer les deux bases (depuis la racine du projet)
docker compose up -d

# 2. Installer et lancer l'interface
cd interface_nosql
pip install -r requirements.txt
python load_data.py ../data/global_emissions.json ../data/global_emissions.ttl
python app.py
# puis ouvrir http://localhost:5000
```

Les deux pastilles en haut de la page doivent afficher le nombre de documents (Meilisearch) et d'enregistrements RDF (Fuseki).
Si une pastille est rouge, le message dit quelle base est vide ou injoignable.

## Données à charger (si les bases sont vides)

Le plus simple, une commande après `docker compose up -d` (crée le dataset Fuseki et charge les deux bases) :

```bash
python load_data.py ../data/global_emissions.json ../data/global_emissions.ttl
```

Ou à la main :

```bash
# Meilisearch (index "emissions", clé primaire doc_id)
curl -X POST 'http://localhost:7700/indexes/emissions/documents?primaryKey=doc_id' \
  -H 'Authorization: Bearer devMasterKeyChangeMe123' -H 'Content-Type: application/json' \
  --data-binary @data/global_emissions.json

# Fuseki (dataset nosql_projet_othmane_abdullah)
curl -u admin:admin -X POST 'http://localhost:3030/nosql_projet_othmane_abdullah/data' \
  -H 'Content-Type: text/turtle' --data-binary @data/global_emissions.ttl
```

Le dataset Fuseki doit d'abord exister (interface http://localhost:3030 > « manage datasets » > créer `nosql_projet_othmane_abdullah`, type TDB2).

## Configuration (variables d'environnement, valeurs par défaut du docker-compose)

| Variable | Défaut |
|---|---|
| `MEILI_URL` | `http://localhost:7700` |
| `MEILI_KEY` | `devMasterKeyChangeMe123` |
| `MEILI_INDEX` | vide = premier index trouvé |
| `FUSEKI_URL` | `http://localhost:3030/nosql_projet_othmane_abdullah` |
| `FUSEKI_USER` / `FUSEKI_PASS` | `admin` / `admin` |

## Les 8 opérations CRUD de la Tâche 3 dans l'interface

| Outil | Opération | Où dans l'interface | Requête exécutée |
|---|---|---|---|
| Meilisearch | Affichage | onglet Meilisearch, bouton Rechercher | `POST /indexes/{index}/search` (texte, filtres pays/année) |
| Meilisearch | Insertion | formulaire « Nouvel enregistrement » | `POST /indexes/{index}/documents` |
| Meilisearch | Modification | bouton Modifier sur une ligne | `POST /indexes/{index}/documents` (même `doc_id`, document fusionné) |
| Meilisearch | Suppression | bouton Supprimer | `DELETE /indexes/{index}/documents/{doc_id}` |
| Fuseki | Affichage | onglet Fuseki, bouton Afficher | `SELECT ?id ?country ?year ?co2 WHERE {...}` |
| Fuseki | Insertion | formulaire « Nouveau triplet » | `INSERT DATA { ex:rec_XXXX a ex:EmissionRecord ; ... }` |
| Fuseki | Modification | bouton Modifier sur une ligne | `DELETE { ?r ex:p ?old } INSERT { ?r ex:p "nouveau" } WHERE {...}` |
| Fuseki | Suppression | bouton Supprimer | `DELETE WHERE { ?r ex:docId "XXXX" ; ?p ?o }` |

L'onglet **Statistiques** ajoute deux requêtes SPARQL d'extraction de connaissance : top des pays par CO2 (`GROUP BY` + `AVG`/`SUM`) et évolution du CO2 d'un pays.

## Synchronisation des deux bases

Dans chaque formulaire, les cases « Écrire dans » permettent d'écrire dans une base ou dans les deux avec le même `doc_id`.
À la suppression, une boîte demande `meili`, `fuseki` ou `both`.
Le RDF ne contient que pays, année et CO2 total ; les autres champs (PIB, population, CH4, N2O) n'existent que dans Meilisearch.

## Sécurité

Les valeurs saisies sont échappées dans les requêtes SPARQL, le `doc_id` est validé (lettres, chiffres, `_`, `-`), et la clé Meilisearch reste côté serveur Flask.
