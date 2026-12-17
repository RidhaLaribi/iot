# Greenhouse AI Health Advisor – prototype du Jalon 2 (Équipe 24, team z)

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
| `edge/` | Projet Wokwi : `sketch.ino` (firmware ESP32, 4 tâches FreeRTOS), `config.h`, `diagram.json` (circuit), `libraries.txt` |
| `fog/` | `docker-compose.yml` (lance tout), `inference/` (service de prévision Python + modèles LightGBM), `mosquitto/config/` (broker local et fichier de contrôle d'accès) |
| `cloud/` | API REST FastAPI (`app.py`) et versions du modèle (`models/`) |
| `tools/` | `node_emulator.py` : nœud ESP32 émulé en Python, pour tester sans Wokwi |
| `tests/` | Configuration d'un broker Python utilisé pour les tests du nœud émulé |

---

## 1. Prérequis

- Un PC avec **Docker Desktop** installé et **démarré** (en bas à gauche de Docker Desktop : « Engine running »).
- Une connexion Internet (téléchargement des images Docker au premier lancement, et broker public).
- Un navigateur, pour Wokwi (un compte Wokwi n'est pas nécessaire pour lancer le projet partagé).

Le premier lancement télécharge environ 300 Mo (images Python et bibliothèques) ; les suivants prennent quelques secondes.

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
le même que celui de l'ESP32 sous Wokwi. Le conteneur `mosquitto` démarre aussi ; il sert au test sans Wokwi (section 6).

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

## 6. Test sans Wokwi (nœud émulé, facultatif)

Le nœud émulé rejoue des mesures réelles du jeu AGC et mesure le délai entre l'envoi d'une mesure et la réception
de la prévision. Il utilise le broker local (Mosquitto, dans Docker) :

1. Dans `fog/docker-compose.yml`, service `inference`, remplacer `MQTT_HOST: broker.emqx.io` par `MQTT_HOST: mosquitto`,
   puis relancer `docker compose up -d`.
2. Récupérer le fichier `forecast_series_clean.csv.gz` (dossier `donnees/` de l'archive « IA_Donnees_Modele_Equipe24 »).
3. Lancer :
   ```
   pip install paho-mqtt numpy
   python tools/node_emulator.py --host localhost --team equipe24 --series forecast_series_clean.csv.gz --n 200
   ```
   Le script affiche le nombre de messages envoyés, reçus et perdus, ainsi que le délai moyen.
4. Remettre `MQTT_HOST: broker.emqx.io` pour revenir au fonctionnement avec Wokwi.

---

## 7. Arrêter

```
cd fog
docker compose down
```

Les données du Cloud sont conservées dans le volume Docker `cloud-data`. Pour les effacer : `docker compose down -v`.

---

## 8. Problèmes fréquents

| Symptôme | Cause et solution |
|---|---|
| `open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified` | Docker Desktop n'est pas démarré : l'ouvrir et attendre « Engine running ». |
| `lookup registry-1.docker.io: no such host` | Pas d'accès Internet ou DNS instable : vérifier la connexion, redémarrer Docker Desktop, relancer la commande. |
| `inference-1` s'arrête au démarrage (`gaierror`) | `broker.emqx.io` n'a pas pu être résolu ; le service redémarre seul (`restart: on-failure`). Sinon : `docker compose start inference`. |
| L'OLED reste sur « Fog HS » | Le service d'inférence ne tourne pas (`docker compose ps`), ou `MQTT_HOST` n'est pas `broker.emqx.io`. |
| Des numéros `seq` en double dans `mosquitto_sub` | Une autre simulation publie sur les mêmes topics (autre onglet Wokwi ou autre membre) : n'en garder qu'une. |
| Le premier build est très long | Téléchargement des bibliothèques Python (numpy, scipy, lightgbm) ; les lancements suivants utilisent le cache. |

---

## 9. Remarques

- Topics préfixés `m2i2a/equipe24/` ; aucune donnée personnelle publiée ; aucun mot de passe dans le projet Wokwi.
- La publication de l'ESP32 est en QoS 0 (la bibliothèque PubSubClient ne publie qu'en QoS 0) ; la prévision du Fog est publiée en QoS 1 et conservée par le broker.
- Sur un broker public, n'importe qui peut publier sur les mêmes topics : l'ESP32 n'accepte que les prévisions qui répondent à l'une de ses 3 dernières mesures (contrôle du numéro `seq`).
- Le fichier de contrôle d'accès (`fog/mosquitto/config/acl`) et les lignes d'authentification de `mosquitto.conf` sont écrits mais pas encore activés.
