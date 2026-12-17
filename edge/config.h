// Configuration du nœud Edge (aucun mot de passe ici : broker public ou local anonyme au Jalon 2).
#pragma once
#define WIFI_SSID      "Wokwi-GUEST"
#define WIFI_PASS      ""
#define MQTT_HOST      "broker.emqx.io"     // option A de l'Annexe F.4 ; local via tunnel : option C
#define MQTT_PORT      1883
#define TEAM           "equipe24"
#define SERRE          "serre1"
#define SAMPLE_S       10                   // simulation : 1 mesure toutes les 10 s = 1 pas de 5 min simulées
#define TOPIC_PUB      "m2i2a/" TEAM "/edge/" SERRE "/mesures"
#define TOPIC_SUB      "m2i2a/" TEAM "/fog/" SERRE "/prevision"
#define FOG_TIMEOUT_MS (3 * SAMPLE_S * 1000UL)   // sans prévision au-delà : mode dégradé local
