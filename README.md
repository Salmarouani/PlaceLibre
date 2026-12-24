# PlaceLibre — Billetterie NoSQL d'événements

**Binôme : Hanae El Haddani & Salma Marouani**  
**Module : Bases de données — Master Data & IA**

Application pédagogique pour concerts, matchs et spectacles. Démonstration de la complémentarité entre MongoDB (documents persistants) et Redis (concurrence, file d'attente et réservations).

## 1. Résumé

- Catalogue d'événements et plans de salle variables (3 événements de démonstration, un événement de charge).
- File FIFO dans Redis : 100 admissions actives au maximum, délai d'admission de 60 s.
- Choix manuel ou automatique d'une place ; réservation de 120 s par défaut.
- Scripts Lua atomiques pour gérer les places, sans compteur susceptible de diverger.
- Paiement **simulé** et émission de billet dans MongoDB par le worker.
- QR code individuel et contrôle à l'entrée, sans double validation.
- MongoDB : agrégations du taux de remplissage, des recettes et des entrées.
- Simulation de 5 000 acheteurs concurrents pour 1 000 places de test.

## 2. Stack et prérequis

| Technologie | Rôle |
|---|---|
| Python 3.11 | Langage backend |
| Flask 3.1.0 | Application web et routes API |
| PyMongo 4.11.3 | Pilote MongoDB |
| redis-py 5.2.1 | Pilote Python Redis |
| MongoDB 7.0 | Salles, événements, billets définitifs et statistiques |
| Redis 7.2 | Inventaire, file, expirations et outbox |
| Lua | Opérations atomiques exécutées dans Redis |
| qrcode[pil] 8.0 | Génération PNG des QR codes (Pillow inclus via extra) |
| aiohttp 3.11.13 | Clients HTTP asynchrones pour le test de charge |
| Gunicorn 23.0.0 | Serveur WSGI Linux, dans le conteneur |
| HTML/CSS/JavaScript | Interface sans framework frontend |
| Docker Compose | Démarrage des quatre services |

### Installation recommandée sur Windows

1. Installer Docker Desktop (avec WSL 2 activé si nécessaire) : https://www.docker.com/products/docker-desktop/
2. Installer un éditeur, par exemple VS Code : https://code.visualstudio.com/
3. Optionnel : MongoDB Compass, pour inspecter les collections : https://www.mongodb.com/products/tools/compass
4. Décompresser le ZIP dans un dossier, par exemple Documents.
5. Ouvrir ce dossier dans VS Code : **File → Open Folder → Billetterie_NoSQL**.
6. Ouvrir un terminal PowerShell intégré : **Terminal → New Terminal**.
7. Vérifier que le terminal se trouve dans le dossier qui contient `compose.yaml` :

```powershell
Get-ChildItem
docker --version
docker compose version
```

Il n'est pas nécessaire d'installer MongoDB, Redis, Python ou les bibliothèques Python séparément : Docker les installe dans les conteneurs. Un accès Internet est nécessaire pour le premier téléchargement des images et dépendances.

### Configuration

```powershell
Copy-Item .env.example .env
```

Le fichier `.env` contient :
- `HOLD_SECONDS=120` : durée du blocage temporaire ;
- `STAFF_PIN=demo1234` : code PIN agent pour le contrôle des billets ;
- `ADMIN_USER=admin` : identifiant de l'espace administrateur ;
- `ADMIN_PASSWORD=admin1234` : mot de passe de l'espace administrateur (vérifié côté serveur, jamais exposé dans le JS) ;
- `FLASK_SECRET_KEY=` : clé secrète de session Flask (optionnelle en local, générée aléatoirement si vide ; recommandez une clé fixe en démonstration multi-redémarrage) ;
- `PUBLIC_URL=http://localhost:5000` : URL utilisée dans les QR codes.

### Lancer le projet

Démarrer Docker Desktop, puis :

```powershell
docker compose up -d --build
docker compose ps
docker compose exec web python seed.py
```

Attendre que MongoDB et Redis soient healthy, et web/worker running. Si nécessaire consulter les logs :

```powershell
docker compose logs -f web worker
```

Quitter les logs avec Ctrl+C (ne coupe pas les services démarrés avec -d). Dans le navigateur, ouvrir **http://localhost:5000**.

Le script d'initialisation peut être relancé normalement : il ne remet pas à zéro un inventaire existant.

### Installation alternative : Python local (facultative)

Si vous préférez modifier le backend et le lancer depuis VS Code, avec les bases dans Docker :

```powershell
docker compose stop web worker
docker compose up -d mongo redis
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python seed.py
python app.py
```

Sous Windows, utiliser le serveur Flask fourni par `app.py` (Gunicorn est réservé aux conteneurs Linux). Si l'activation PowerShell est bloquée, utilisez directement `.\.venv\Scripts\python.exe` à la place de python, sans modifier vos politiques de sécurité. Dans un **deuxième terminal** du même dossier, activez le même environnement et lancez :

```powershell
python worker.py
```

Dans ce mode, `.env` n'est pas automatiquement chargé par config.py ; les valeurs par défaut fonctionnent. Pour changer un paramètre avant de lancer Python, définissez-le dans chaque terminal, par exemple `$env:HOLD_SECONDS="15"`. Ne lancez pas les conteneurs web et worker simultanément avec les processus locaux sur le même port. Pour tester avec 5 000 clients, préférer le démarrage Docker/Gunicorn.

## 3. Architecture

```
Navigateur (HTML / CSS / JS)                  simulate.py (clients HTTP)
              |                                           |
              +-------------------+-----------------------+
                                  |
                           Flask / API REST
                            /             \
                    MongoDB              Redis
              rooms / events / tickets   stock / file / holds / outbox
                            ^             |
                            |             v
                            +-------- worker.py
```

```
Billetterie_NoSQL/
├── app.py                 # Pages Flask et routes HTTP
├── config.py              # Connexion aux deux bases + paramètres
├── inventory.py           # Fonctions Python appelant le script Lua
├── models.py              # Index, écriture billets, agrégations MongoDB
├── seed.py                # Salles, événements et stock initial
├── worker.py              # Admission, expiration, persistance des billets
├── simulate.py            # 5 000 acheteurs asynchrones
├── reset_test.py          # Réinitialisation ciblée de test-charge
├── lua/
│   └── inventory.lua      # Transactions métier atomiques Redis
├── templates/
│   └── index.html         # Interface
├── static/
│   ├── app.js             # Appels API, file, plan, QR et statistiques
│   └── style.css
├── tests/
│   ├── test_integration.py # Concurrence et tests métier réels
│   └── test_lua_mock.lua   # Tests Lua hors ligne, sans Redis réel
├── requirements.txt
├── Dockerfile
├── compose.yaml
├── .env.example
└── README.md
```

Quatre services : `mongo`, `redis`, `web`, `worker`. Les bases ne communiquent jamais directement. Flask orchestre la réservation dans Redis ; le worker consomme les écritures en attente et persiste les billets dans MongoDB.

## 4. MongoDB : modèle documentaire

Base : `billetterie` ; collections : `rooms`, `events`, `tickets`.

### room

```javascript
{
  _id: "arena",
  name: "Arena de Casablanca",
  capacity: 120,
  sections: ["VIP", "STANDARD"],
  seats: [
    {id: "VIP-01-01", section: "VIP", row: 1, number: 1},
    {id: "VIP-01-02", section: "VIP", row: 1, number: 2}
    // ... autres places
  ]
}
```

L'imbrication des places dans la salle permet des plans différents, sans avoir besoin d'un schéma SQL fixe.

### event

```javascript
{
  _id: "concert",
  name: "Concert Atlas Live",
  kind: "Concert",
  date: "2027-02-20 20:00",
  room_id: "arena",
  capacity: 120,
  tariffs: {VIP: 45000, STANDARD: 20000},
  test_only: false,
  inventory_initialized: true
}
```

Les montants sont en centimes de MAD pour éviter les erreurs d'arrondi. 45000 = 450 MAD. Les références room_id relient une salle à plusieurs événements.

### ticket

```javascript
{
  _id: "identifiant-aleatoire",
  event_id: "concert",
  seat_id: "VIP-01-01",
  price_cents: 45000,
  issued_at: ISODate("2027-01-15T10:00:00Z"),
  used: false,
  used_at: null
}
```

Relation : 1 événement -> N billets. Le prix est copié lors de l'achat pour conserver le prix payé, même si le tarif évolue ultérieurement.

Index obligatoire, créé par seed.py :

```javascript
db.tickets.createIndex({event_id: 1, seat_id: 1}, {unique: true})
```

Ainsi, deux documents ne peuvent pas contenir le même couple (event_id, seat_id).

## 5. Redis : modèle clé-valeur

Toutes les clés sont préfixées `event:{id}:`. Exemple : `event:{concert}:queue`. Les accolades font partie de la clé.

| Suffixe | Type Redis | Utilisation |
|---|---|---|
| ready | String | Inventaire initialisé |
| queue | List | RPUSH pour entrer, LPOP pour admettre en FIFO |
| waiting | Set | Éviter les doublons de file d'un même token |
| admitted | Sorted Set | Score = fin du délai d'admission |
| available | Sorted Set | Membres = identifiants des places libres |
| prices | Hash | place -> centimes MAD |
| holds | Hash | token -> données de la réservation (JSON) |
| expiry | Sorted Set | token -> date d'expiration en millisecondes |
| sold | Hash | place -> identifiant du billet |
| confirmed | Hash | token -> billet de la confirmation précédente |
| pending | Hash | ticket_id -> billet à persister (outbox) |

Décompte des places libres : ZCARD(available). Une place est retirée avec ZREM dans un script Lua ; son score est 0 (tri lexicographique pour le choix automatique). Aucun compteur indépendant ne risque de diverger du stock.

L'invariant à maintenir est :

**Capacité = nombre de places libres + nombre de places réservées + nombre de places vendues.**

### File virtuelle

1. Chaque acheteur reçoit un UUID généré côté serveur.
2. RPUSH ajoute son token en fin de liste.
3. Le worker appelle tick, qui admet avec LPOP, dans l'ordre FIFO, jusqu'à disposer d'au plus 100 admissions actives.
4. Le navigateur interroge le statut avec LPOS / ZSCORE.
5. L'admission dure 60 secondes et est consommée lorsque l'acheteur réserve avec succès.

FIFO signifie ordre d'admission, pas nécessairement ordre de paiement, car les acheteurs admis peuvent prendre des durées différentes pour choisir leur place. Une admission expirée peut être suivie d'une nouvelle entrée dans la file.

### Réservation et expiration

Le script Lua vérifie atomiquement :
- le token est admis et non expiré ;
- la place existe et est encore disponible ;
- ZREM retire exactement une place libre ;
- HSET enregistre la réservation ;
- ZADD ajoute l'instant d'expiration.

```lua
-- Extrait pédagogique du mécanisme anti-survente
if redis.call("ZREM", available, seat) ~= 1 then
    return error("SEAT_UNAVAILABLE")
end
redis.call("HSET", holds, token, cjson.encode(reservation))
redis.call("ZADD", expiry, expiration, token)
```

Dans le véritable script, d'autres vérifications complètent cet extrait. Les variables sont définies dans lua/inventory.lua. Un deuxième acheteur ne peut pas retirer la même place. Le worker recherche les expirations avec ZRANGEBYSCORE et remet les places expirées dans available. Il ne s'agit pas d'un simple TTL Redis : le Sorted Set et le worker permettent de libérer aussi la place, pas uniquement de supprimer les données de réservation.

La confirmation vérifie elle aussi l'expiration (horloge Redis), donc une réservation tardive ne peut pas être validée, même si le worker n'a pas encore exécuté le nettoyage.

### Coordination entre Redis et MongoDB : outbox

Les écritures Redis et MongoDB ne forment pas une transaction distribuée commune. Pour limiter les incohérences en cas de panne :

1. Dans le même script Lua, la place devient vendue et un billet est ajouté à pending.
2. Le worker lit les messages pending et insère le document de billet dans MongoDB avec upsert et $setOnInsert.
3. Seulement après une écriture confirmée dans MongoDB, le worker supprime le message de Redis.
4. En cas d'échec, le worker réessaie. L'identifiant du billet reste identique et l'index unique empêche un double billet.
5. Le client reçoit un QR code uniquement quand le document MongoDB existe.

Une nouvelle tentative de confirmation avec le même token renvoie toujours le même billet (idempotence). Une panne de MongoDB peut retarder l'émission et les statistiques mais ne libère pas une place déjà vendue. Redis fonctionne ici avec AOF, appendfsync always, volume persistant et politique noeviction. MongoDB utilise un volume persistant et un write concern journalisé.

Si l'inventaire Redis disparaît alors que MongoDB indique qu'il a déjà été initialisé, seed.py refuse de le recréer automatiquement. Ne pas exécuter FLUSHALL/FLUSHDB pendant les ventes. La perte simultanée des volumes, la réplication/failover, la restauration après sinistre et la sécurité de production ne sont pas couvertes par ce prototype.

## 6. Démonstration de l'interface & Espace Administrateur

### Parcours client
1. Ouvrir **http://localhost:5000**.
2. Utiliser la barre de recherche et les filtres (catégorie, ville, date) dans **Événements à venir**.
3. Cliquer sur **Réserver maintenant** pour lancer le parcours guidé en 5 étapes :
   1. Choix de l'événement ;
   2. File d'attente virtuelle FIFO avec barre de progression ;
   3. Sélection de la place sur le plan interactif (vert = disponible, rose = sélectionnée, orange = temporairement réservée, gris = vendue) ;
   4. Confirmation de la réservation avec compte à rebours synchronisé sur l'horloge Redis ;
   5. Génération du billet électronique QR code (téléchargeable, imprimable et enregistré dans **Mes billets**).
4. Pour démontrer l'expiration, bloquer une place sans confirmer et attendre `HOLD_SECONDS` (120 s par défaut). La place redevient automatiquement verte.
5. **Contrôle des billets** (`/control`) : saisir le PIN agent (`demo1234` par défaut), choisir l'événement et valider. Les 4 états sont clairement affichés : *Billet valide*, *Billet déjà utilisé*, *Billet introuvable*, *Billet associé à un autre événement*.

### Espace administrateur (`/admin`)
1. Ouvrir **http://localhost:5000/admin** et se connecter avec `ADMIN_USER` / `ADMIN_PASSWORD` (`admin` / `admin1234` par défaut, configurables dans `.env`).
2. Consulter les KPIs temps réel (total événements, billets vendus, places disponibles, réservations temporaires, chiffre d'affaires en MAD, taux de remplissage, files d'attente).
3. Cliquer sur **Créer un événement** (`/admin/create`) pour :
   - renseigner les métadonnées (nom, description, catégorie, date/heure, ville, lieu, image de couverture par URL ou importation PNG/JPG/WEBP/GIF) ;
   - choisir une salle existante **ou** créer une nouvelle salle personnalisée (nombre de sections, noms, rangées, places par rangée, prix en MAD) ;
   - prévisualiser la capacité totale et le plan des places avant validation.
4. Après validation, le backend enregistre la salle/événement dans MongoDB, initialise atomiquement Redis via `inventory.initialize()`, puis publie l'événement uniquement si les deux bases ont réussi (en cas d'échec partiel, aucun événement incomplet n'est ouvert à la vente).
5. Depuis le tableau de gestion : consulter les statistiques détaillées par section, modifier un événement (les tarifs/capacité/plan sont verrouillés dès qu'un billet ou une réservation existe), fermer/réouvrir/archiver, ou supprimer uniquement lorsqu'aucune activité ni aucun billet n'existe.

Le QR code contient un lien vers /control?ticket=<id>, qui ouvre le formulaire, mais n'effectue pas lui-même la validation. Un agent doit fournir le PIN et sélectionner l'événement. Pour scanner depuis un téléphone sur le même réseau, définir PUBLIC_URL (dans .env) sur l'adresse IPv4 locale du PC : par exemple http://192.168.x.x:5000, autoriser le port 5000 sur le réseau privé si nécessaire, puis recréer web avec Docker Compose et générer un nouveau QR. Ne pas exposer cette application de démonstration sur Internet.

## 7. API REST (app.py)

| Méthode | Endpoint | Rôle / JSON |
|---|---|---|
| GET | /api/events | Liste des événements publics |
| GET | /api/events/concert | Métadonnées + salle + inventaire |
| POST | /api/events/concert/queue | Entrer dans la file, corps {} |
| GET | /api/events/concert/queue/<token> | Position ou admission |
| POST | /api/events/concert/reserve | {"token":"...", "seat":"VIP-01-01"} ; seat facultatif |
| POST | /api/events/concert/confirm | {"token":"..."} ; 202 = vente acceptée, émission en cours |
| GET | /api/tickets/<ticket_id> | Billet MongoDB |
| GET | /api/tickets/<ticket_id>/qr | PNG du QR |
| POST | /api/control | {"ticket_id":"...", "event_id":"concert"}, header X-Staff-Pin |
| GET | /api/stats | Statistiques MongoDB |
| GET | /api/control/events | Liste des événements (y compris fermés) pour le contrôle |
| GET | /api/admin/session | État de session administrateur |
| POST | /api/admin/login | Connexion administrateur (cookie HttpOnly) |
| POST | /api/admin/logout | Déconnexion administrateur |
| GET | /api/admin/dashboard | KPIs et liste complète des événements (protégé) |
| GET/POST | /api/admin/rooms | Liste et création de salles réutilisables (protégé) |
| GET/POST | /api/admin/events | Liste et création événement + init Redis atomique (protégé) |
| GET | /api/admin/events/<id>/stats | Statistiques détaillées par section (protégé) |
| PATCH/PUT | /api/admin/events/<id> | Modification métadonnées (et tarifs si aucune activité) (protégé) |
| POST | /api/admin/events/<id>/status | Ouvrir / fermer / archiver (protégé) |
| DELETE | /api/admin/events/<id> | Suppression sécurisée uniquement sans activité (protégé) |
| POST | /api/admin/upload | Importation d'une image de couverture (protégé) |

Exemple PowerShell (le worker doit fonctionner) :

```powershell
$base = "http://localhost:5000/api"
$join = Invoke-RestMethod -Method Post -Uri "$base/events/concert/queue" -ContentType "application/json" -Body '{}'
$token = $join.token
Start-Sleep -Seconds 1
Invoke-RestMethod "$base/events/concert/queue/$token"
$body = @{token=$token; seat="VIP-01-01"} | ConvertTo-Json
$hold = Invoke-RestMethod -Method Post -Uri "$base/events/concert/reserve" -ContentType "application/json" -Body $body
$hold.reservation
$buy = Invoke-RestMethod -Method Post -Uri "$base/events/concert/confirm" -ContentType "application/json" -Body (@{token=$token} | ConvertTo-Json)
$tid = $buy.ticket.id
Start-Sleep -Seconds 1
Invoke-RestMethod "$base/tickets/$tid"
```

Vérifiez que le statut est ADMITTED avant la réservation ; si la place est déjà prise, choisissez une autre place. Si le billet n'est pas encore dans MongoDB après une seconde, réinterrogez son endpoint. L'interface web réalise automatiquement ces étapes.

## 8. Inspection des deux bases

### MongoDB

Dans Compass : saisir `mongodb://localhost:27017`, puis base `billetterie`.

Ou utiliser mongosh dans Docker :

```powershell
docker compose exec mongo mongosh billetterie
```

```javascript
show collections
db.rooms.findOne({_id: "arena"})
db.events.find({}, {name: 1, capacity: 1, tariffs: 1})
db.tickets.find({}, {event_id:1, seat_id:1, price_cents:1, used:1})
db.tickets.getIndexes()
```

Quitter avec `exit`.

### Redis

```powershell
docker compose exec redis redis-cli
```

```text
SCAN 0 MATCH event:{concert}:* COUNT 100
LLEN event:{concert}:queue
LRANGE event:{concert}:queue 0 9
ZCARD event:{concert}:available
ZRANGE event:{concert}:available 0 9
HLEN event:{concert}:holds
ZRANGE event:{concert}:expiry 0 -1 WITHSCORES
HLEN event:{concert}:sold
HLEN event:{concert}:pending
HLEN event:{concert}:prices
```

Les clés de structures vides peuvent ne pas exister dans Redis. Quitter avec `exit`.

## 9. Agrégation MongoDB

L'implémentation complète se trouve dans models.py / statistics() : elle joint la collection tickets à events afin d'afficher également les événements sans aucune vente.

### Recettes et nombre de billets

Exemple simple à exécuter dans mongosh :

```javascript
db.tickets.aggregate([
  {$group: {
    _id: "$event_id",
    billets_vendus: {$sum: 1},
    recettes_centimes: {$sum: "$price_cents"}
  }},
  {$project: {
    _id: 0,
    event_id: "$_id",
    billets_vendus: 1,
    recettes_MAD: {$divide: ["$recettes_centimes", 100]}
  }}
])
```

### Taux de remplissage

```javascript
db.events.aggregate([
  {$lookup: {from: "tickets", localField: "_id", foreignField: "event_id", as: "tickets"}},
  {$project: {
    name: 1, capacity: 1, vendus: {$size: "$tickets"}
  }},
  {$addFields: {
    remplissage_pct: {$round: [
      {$multiply: [{$divide: ["$vendus", "$capacity"]}, 100]}, 2
    ]}
  }}
])
```

Toutes les capacités du jeu initial sont positives. La pipeline du projet gère aussi une capacité égale à zéro.

Exemple : 80 billets vendus pour 120 places, taux = 80 / 120 × 100 = 66,67 %. Les recettes sont la somme des prix réellement payés, pas le nombre de billets multiplié par un prix unique (il existe plusieurs tarifs).

### Contrôle à l'entrée

find_one_and_update utilise le filtre {_id: ticket_id, event_id: ..., used: false}, puis définit used=true. La mise à jour d'un document est atomique dans MongoDB ; deux agents concurrents ne peuvent pas valider deux fois le même billet.

## 10. Tests et simulation

### Tests d'intégration (réels)

Après avoir démarré tous les services et exécuté seed.py :

```powershell
docker compose exec web python -m tests.test_integration
docker compose exec web python -m tests.test_admin_integration
```

Le test `test_admin_integration` vérifie la protection des routes admin, la validation backend, la création d'un événement avec salle personnalisée, l'initialisation Redis, la mise à jour tarifaire verrouillée après vente, la réservation/QR/contrôle sur un événement nouvellement créé, la fermeture, et la suppression sécurisée.

Le test crée et nettoie un événement temporaire indépendant. Il vérifie :
- 20 acheteurs concurrents tentent la même place → un seul obtient la réservation ;
- réessayer une réservation ne bloque pas une deuxième place ;
- deux confirmations concurrentes → même billet ;
- expiration restitue la place, confirmation tardive refusée ;
- génération d'un PNG QR ;
- deux scans concurrents → une seule entrée autorisée ;
- cohérence des agrégations (1 billet sur 3, 100 MAD, 1 entrée).

### Charge : 5 000 acheteurs

Exécuter depuis le conteneur web :

```powershell
docker compose exec web python simulate.py --buyers 5000 --connections 200
```

5000 tâches asynchrones démarrent sur un même signal ; au maximum 200 connexions HTTP sont actives simultanément pour préserver les ressources du PC. Vous pouvez ajuster --connections. Il s'agit de 5000 clients logiques simultanés, pas nécessairement 5000 connexions TCP physiques. Tous passent par l'API Flask, la file Redis, la réservation puis la confirmation.

L'événement test-charge comporte exactement 1000 places à 100 MAD. Il est séparé des 3 événements publics. **Résultat attendu**, pas une mesure réalisée :

| Mesure | Valeur attendue |
|---|---:|
| Acheteurs | 5000 |
| Places initiales | 1000 |
| Billets émis | 1000 |
| Refus normaux (NO_SEAT) | 4000 |
| Doublons d'une même place | 0 |
| Places libres après vente | 0 |
| Stock Redis vendu | 1000 |
| Billets MongoDB | 1000 |
| Taux de remplissage | 100 % |
| Recettes | 100 000 MAD |

Le script mesure la durée, vérifie la capacité, les doublons, la conservation du stock et l'égalité Redis/MongoDB après vidage de pending. Un échec retourne un code non nul : ne présentez pas comme réel un résultat attendu. Prenez des captures du terminal et du dashboard après vos propres tests. Le débit et le temps dépendent de la machine, du nombre de connexions, de Docker et de la journalisation ; si des erreurs ou timeouts se produisent, examiner les logs et réduire/ajuster --connections avant de réessayer.

### Refaire le test (sans effacer les autres événements)

Arrêter les processus qui vendent ou émettent des billets ; uniquement en dehors de toute utilisation :

```powershell
docker compose stop web worker
docker compose run --rm web python reset_test.py --yes
docker compose up -d web worker
docker compose exec web python simulate.py
```

reset_test.py supprime seulement les billets et clés de test-charge puis reconstitue ses 1000 places. Ne jamais réinitialiser un événement réel en cours de vente.

### Arrêter / nettoyer

```powershell
docker compose down
```

Les volumes et données sont conservés. Si et seulement si vous voulez effacer définitivement toutes les données de démonstration, y compris les événements et billets :

```powershell
docker compose down -v
```

Puis reconstruire et exécuter seed.py. Ne faites pas ceci pour une base réelle.

## 11. Répartition proposée du travail

| Hanae | Salma | Ensemble |
|---|---|---|
| Modélisation MongoDB (rooms, events, tickets) | Modélisation Redis et file FIFO | Architecture & Docker |
| Index unique et agrégations | Lua, réservation et expiration | Tests d'intégration |
| Génération QR et contrôle | Worker et simulation asynchrone | Interface et soutenance |

## 12. Vérification et limites

Vérifications effectuées lors de la préparation : syntaxe Python, JavaScript, Lua et YAML ; test des transitions de Lua avec un substitut Redis hors ligne. Les opérations réelles contre MongoDB+Redis, l'interface Flask et le débit à 5000 acheteurs nécessitent d'exécuter la stack Docker ; cet environnement de création ne dispose pas de Docker ni des serveurs. Le test d'intégration et la simulation sont fournis mais leurs résultats réels ne sont pas revendiqués.

Choix pédagogiques : paiement fictif, une place par réservation, données fictives, identifiants UUID, PIN de démonstration, plans en rangées/sections, serveur Redis autonome, aucune inscription utilisateur. Pas de paiement bancaire, de gestion des remboursements, de contrôle d'identité, de chiffrement HTTPS, de comptes agents complets ni de haute disponibilité. Ce n'est pas une billetterie prête à être exposée publiquement. La cohérence Redis/MongoDB est éventuelle : le tableau MongoDB peut avoir un léger retard lors d'un pic de ventes.

## 13. Documentation de référence

- Redis Lua : https://redis.io/docs/latest/develop/interact/programmability/eval-intro/
- MongoDB index uniques : https://www.mongodb.com/docs/manual/core/index-unique/
- MongoDB atomicité : https://www.mongodb.com/docs/manual/core/write-operations-atomicity/

## Checklist du cahier des charges

- [x] Plans de salles variables et événements dans MongoDB
- [x] File virtuelle Redis Lists
- [x] Réservation avec expiration Redis Sorted Set et worker
- [x] Absence de survente par script atomique + index unique
- [x] Script de simulation 5000 acheteurs
- [x] Génération et contrôle du QR code
- [x] Agrégations MongoDB : taux de remplissage et recettes
- [x] Interface web, Docker Compose et instructions
- [ ] Exécuter les tests sur les vrais serveurs et mesurer les performances
