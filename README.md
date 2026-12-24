# Greenhouse AI Health Advisor – prototype du Jalon 3 (Équipe 24, team z)

Un ESP32 simulé sous Wokwi mesure la température, l'humidité, la lumière et l'humidité du sol d'une serre de tomates.
Il envoie ses mesures par MQTT au Fog (un PC avec Docker). Le Fog prévoit, avec un modèle LightGBM, la température
maximale et l'humidité maximale des 2 prochaines heures, puis renvoie cette prévision à l'ESP32, qui l'affiche
(écran OLED, LEDs, buzzer). Le Fog transmet aussi les mesures au Cloud (API REST + base SQLite).

```
ESP32 (Wokwi) ──MQTT──► broker.emqx.io ◄──MQTT── Fog : service d'inférence (Docker) ──REST──► Cloud (Docker)
```

Projet Wokwi : https://wokwi.com/projects/482502042472956929

---

## Contenu du dossier

| Dossier | Contenu |
|---|---|
| `edge/` | Projet Wokwi : `sketch.ino` (firmware ESP32, 4 tâches FreeRTOS), `config.h`, `diagram.json` (circuit), `libraries.txt` ; `greenhouse_model_q.h` (modèle quantifié exporté en C pour l'Edge) |
| `fog/` | `docker-compose.yml` (lance tout), `inference/` (service de prévision Python + modèles LightGBM), `mosquitto/config/` (broker local et fichier de contrôle d'accès), `grafana/provisioning/` (source SQLite et tableau de bord) |
| `cloud/` | API REST FastAPI (`app.py`), versions du modèle (`models/`) et entraînement (`training/` : jeu de données, modèles, validation, quantification) |
| `tools/` | `node_emulator.py` : nœud ESP32 émulé en Python, pour tester sans Wokwi |
| `tests/` | `test_securite.py` (tests du broker sécurisé) et résultats des essais (`resultats/`) |

---

## 1. Prérequis

- Un PC avec **Docker Desktop** installé et **démarré** (en bas à gauche de Docker Desktop : « Engine running »).
- Une connexion Internet (téléchargement des images Docker au premier lancement, et broker public).
- Un navigateur, pour Wokwi (un compte Wokwi n'est pas nécessaire pour lancer le projet partagé).

Le premier lancement télécharge environ 300 Mo (images Python et bibliothèques) ; les suivants prennent quelques secondes.

---

**Mots de passe (obligatoire, une seule fois)** : dans le dossier `fog/`, copier `.env.example` en `.env`,
puis remplacer `MQTT_EDGE_PASSWORD`, `MQTT_FOG_PASSWORD` et `GRAFANA_ADMIN_PASSWORD` par vos mots de passe. Sans ce fichier,
`docker compose` s'arrête avec le message indiquant de le créer à partir de `.env.example`.
Le fichier `.env` ne doit jamais être publié ni collé dans le projet Wokwi.

---

## 2. Lancer le Fog et le Cloud

Dans un terminal, depuis ce dossier :

```
cd fog
docker compose up --build
```

Ce qu'il faut voir dans les journaux :

- `cloud-1 | Uvicorn running on http://0.0.0.0:8000`
- `inference-1 | abonné à m2i2a/equipe24/edge/+/mesures`

Vérification : ouvrir http://localhost:8000/api/modele/latest dans le navigateur. On doit obtenir un JSON
avec `"version": "local-1"` et deux sommes de contrôle `sha256`.

Le service d'inférence se connecte au broker public `broker.emqx.io` (réglage `MQTT_HOST` dans `docker-compose.yml`),
le même que celui de l'ESP32 sous Wokwi. Le conteneur `mosquitto` démarre aussi : c'est le broker sécurisé du Fog
(mots de passe et contrôle d'accès), utilisé en mode sécurisé (section 6).

Au démarrage, le Fog télécharge la dernière version du modèle publiée par le Cloud : le journal affiche
`modèle mis à jour : cloud-2026-12-18`.

---

## 3. Lancer l'ESP32 sous Wokwi

1. Ouvrir https://wokwi.com/projects/482502042472956929
2. Cliquer sur ▶ (Start the simulation).
3. Le moniteur série affiche `WiFi OK`, puis toutes les 10 s :
   - `TX seq=…  T=…  HR=…  lux=…` : la mesure envoyée ;
   - `RX prevision : Tmax2h=…  HRmax2h=…  etat=…` : la prévision reçue du Fog.
4. L'écran OLED affiche « Serre1 Fog OK », T max 2h, HR max 2h et l'état BON / MOYEN / MAUVAIS.

Une mesure toutes les 10 s représente un pas de 5 minutes. Le Fog démarre avec 24 h d'historique rejoué
(une journée réelle du jeu de données AGC, fichier `fog/inference/warmup_24h.csv`) : la prévision est donc
disponible dès la première mesure.

Pour recréer le projet à partir des fichiers : nouveau projet ESP32 sur wokwi.com, coller `edge/sketch.ino`,
`edge/diagram.json`, ajouter un fichier `config.h` avec le contenu de `edge/config.h`, et ajouter les 5 bibliothèques
de `edge/libraries.txt` dans le Library Manager.

---

## 4. Observer les échanges

**Messages MQTT** (dans un deuxième terminal) :

```
docker run --rm -it eclipse-mosquitto mosquitto_sub -h broker.emqx.io -t "m2i2a/equipe24/#" -v
```

On voit alterner `m2i2a/equipe24/edge/serre1/mesures` (la mesure de l'ESP32) et
`m2i2a/equipe24/fog/serre1/prevision` (la réponse du Fog, avec le même numéro `seq`).

**Données reçues par le Cloud** : http://localhost:8000/api/mesures?limit=3
(chaque ligne contient la mesure et la prévision correspondante).

---

## Tableau de bord

Le service `grafana` (provisionné automatiquement depuis `fog/grafana/provisioning/`) affiche en temps réel les mesures et prévisions stockées dans la base SQLite du Cloud (`/data/cloud.db`, montée en lecture seule) :

- **URL** : http://localhost:3000 (le tableau de bord « Serre 1 – Greenhouse AI Health Advisor » s'ouvre directement en page d'accueil, sur la dernière heure, rafraîchi toutes les 10 s).
- **Connexion** : identifiant `admin`, mot de passe pris dans `fog/.env` (`GRAFANA_ADMIN_PASSWORD`).

**Rôle des panneaux :**

- **Ligne 1 (état instantané)** :
  - *État actuel* : diagnostic global (`BON` vert, `MOYEN` orange, `MAUVAIS` rouge).
  - *T*, *HR*, *Lumière*, *Sol* : dernières valeurs mesurées dans la serre (température °C, humidité relative %, éclairement lux, humidité du sol %).
  - *T max 2h prévue* et *HR max 2h* : maxima prévus par le Fog sur les 2 prochaines heures.
  - *Fog (âge)* : temps écoulé depuis la dernière mesure reçue en secondes (vert si < 30 s, rouge au-delà pour signaler une perte de flux).
  - *Modèle* : version du modèle LightGBM utilisée pour l'inférence.
- **Ligne 2 (courbes et seuils agronomiques)** :
  - *Température mesurée et T max 2h prévue* : comparaison mesure / prévision avec les seuils d'alerte à 27 °C (orange) et 30 °C (rouge).
  - *Humidité mesurée et HR max 2h prévue* : comparaison mesure / prévision avec le seuil à 90 % (orange).
  - *Risque maladie (`h90_24h`)* : heures cumulées à HR ≥ 90 % sur les 24 dernières heures, avec seuils à 8 h (orange) et 12 h (rouge).
- **Ligne 3 (suivi des alertes et performance)** :
  - *Alertes (`etat ≠ BON`)* : tableau des événements d'alerte (heure, état, T max prévue, HR max prévue, codes d'alerte chaleur et humidité).
  - *Latence de calcul du Fog (`lat_fog_ms`)* : temps d'exécution de l'inférence côté Fog en millisecondes.

---

## 5. Essais à reproduire

Pendant la simulation, cliquer sur le DHT22 pour régler la température et l'humidité.
Après chaque changement, attendre environ 30 s (le filtre médiane de l'ESP32 porte sur 5 mesures).

| Essai | Action | Résultat attendu |
|---|---|---|
| 1. Normal | 24 °C, 40 % | BON, LED verte |
| 2. Chaleur | 27 °C | MOYEN, LED orange |
| 3. Forte chaleur | 31 °C | MAUVAIS, LED rouge, buzzer, relais du ventilateur |
| 4. Panne du Fog | garder 31 °C ; dans `fog/` : `docker compose stop inference`, attendre 40 s | OLED « Fog HS – Mode local » ; LED rouge (décision locale de l'ESP32) ; le moniteur série n'affiche plus que des `TX` |
| 5. Reprise | `docker compose start inference`, attendre 30 s | retour à « Fog OK » et à la prévision |
| 6. Humidité | 24 °C, 95 % | MOYEN, LED orange ; `"alerte_humidite": 1` dans `/api/mesures` |

Règle de l'état : MAUVAIS si T max prévue ≥ 30 °C ou si l'humidité est restée ≥ 90 % pendant 12 h sur les 24 dernières ;
MOYEN si T max prévue ≥ 27 °C, si HR max prévue ≥ 90 %, ou si l'humidité est restée ≥ 90 % pendant 8 h ; sinon BON.

---

## 6. Mode sécurisé : broker Mosquitto avec mots de passe et contrôle d'accès

Le broker du Fog refuse les connexions anonymes et n'autorise que deux comptes, chacun limité à ses topics
(`fog/mosquitto/config/acl`) :

| Compte | Peut publier | Peut lire |
|---|---|---|
| `edge24` | `m2i2a/equipe24/edge/+/mesures` | `m2i2a/equipe24/fog/+/prevision` |
| `fog24` | `m2i2a/equipe24/fog/+/prevision` | `m2i2a/equipe24/edge/+/mesures` |

**Tests de sécurité** (12 vérifications : connexions refusées, publications et lectures interdites) :

```
pip install paho-mqtt numpy
python tests/test_securite.py --host localhost --edge-pass <MQTT_EDGE_PASSWORD> --fog-pass <MQTT_FOG_PASSWORD>
```

**Chaîne complète sécurisée** avec le nœud émulé (Wokwi ne peut pas joindre ce broker sans tunnel) :

1. Dans `fog/.env` : `MQTT_HOST=mosquitto`, `MQTT_USER=fog24`, `MQTT_PASS=` le mot de passe de fog24 ; puis `docker compose up -d`.
2. Récupérer `series_clean.csv.gz` (produit par `cloud/training/build_dataset.py`, voir section 7).
3. Lancer :
   ```
   python tools/node_emulator.py --host localhost --user edge24 --password <MQTT_EDGE_PASSWORD> --qos 1 --series series_clean.csv.gz --n 300
   ```
   Le script affiche les messages envoyés, reçus et perdus, et le délai mesure → prévision.
4. Pour revenir à la démonstration avec Wokwi : `MQTT_HOST=broker.emqx.io`, `MQTT_USER=` et `MQTT_PASS=` vides, puis `docker compose up -d`.

---

## 7. Pipeline IA : données, entraînement, quantification

Dans `cloud/training/` (Python 3.10 ou plus) :

```
pip install -r requirements.txt
python build_dataset.py --agc <dossier de l'archive Autonomous Greenhouse Challenge extraite> --out data
python train.py --data data/dataset.csv.gz --models ../models --out results
python quantize_export.py --models ../models --data data/dataset.csv.gz --out-h ../../edge/greenhouse_model_q.h --out results
```

- `build_dataset.py` : 281 428 exemples (26 variables, 2 cibles) à partir des 6 serres de l'archive.
- `train.py` : validation stricte (persistance, régression linéaire de référence, LightGBM), puis modèle final
  déposé dans `cloud/models` avec un numéro de version ; le Fog le télécharge au prochain contrôle.
- `quantize_export.py` : export C en float et en version quantifiée (int16 / int8), contrôle de cohérence avec gcc.
  Nécessite `gcc` (sous Windows : WSL ou MinGW).

Résultats déjà calculés : `cloud/training/results/validation.json` et `quantification.json`.
L'archive de données (Autonomous Greenhouse Challenge, 2e édition) est publique : https://data.4tu.nl/articles/_/12764777/2

---

## 8. Arrêter

```
cd fog
docker compose down
```

Les données du Cloud sont conservées dans le volume Docker `cloud-data`. Pour les effacer : `docker compose down -v`.

---

## 9. Problèmes fréquents

| Symptôme | Cause et solution |
|---|---|
| `open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified` | Docker Desktop n'est pas démarré : l'ouvrir et attendre « Engine running ». |
| `lookup registry-1.docker.io: no such host` | Pas d'accès Internet ou DNS instable : vérifier la connexion, redémarrer Docker Desktop, relancer la commande. |
| `inference-1` s'arrête au démarrage (`gaierror`) | `broker.emqx.io` n'a pas pu être résolu ; le service redémarre seul (`restart: on-failure`). Sinon : `docker compose start inference`. |
| L'OLED reste sur « Fog HS » | Le service d'inférence ne tourne pas (`docker compose ps`), ou `MQTT_HOST` n'est pas `broker.emqx.io` dans `fog/.env`. |
| `Créer fog/.env à partir de .env.example` | Le fichier `fog/.env` manque : voir la section 1. |
| `inference-1` : `Not authorized` | Mode sécurisé avec un mauvais compte ou mot de passe dans `fog/.env` (`MQTT_USER=fog24`). |
| Des numéros `seq` en double dans `mosquitto_sub` | Une autre simulation publie sur les mêmes topics (autre onglet Wokwi ou autre membre) : n'en garder qu'une. |
| Le premier build est très long | Téléchargement des bibliothèques Python (numpy, scipy, lightgbm) ; les lancements suivants utilisent le cache. |

---

## 10. Remarques

- Topics préfixés `m2i2a/equipe24/` ; aucune donnée personnelle publiée ; aucun mot de passe dans le projet Wokwi ni dans l'archive (fichier `fog/.env` local).
- QoS : prévision du Fog en QoS 1, conservée par le broker ; mesures en QoS 1 avec le nœud émulé. L'ESP32 publie en QoS 0 (la bibliothèque PubSubClient ne publie qu'en QoS 0) : une mesure perdue est remplacée 5 min plus tard et détectée par le numéro `seq`.
- Sur le broker public, l'ESP32 n'accepte que les prévisions qui répondent à l'une de ses 3 dernières mesures (contrôle du numéro `seq`).
