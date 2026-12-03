# Déployer un serveur MLflow sur GCP Cloud Run

Tutoriel pas à pas, de A à Z : à la fin, vous avez un **serveur MLflow en ligne**, avec une URL publique en `https://….run.app`, qui stocke ses métadonnées dans **PostgreSQL (Neon)** et ses artefacts dans **S3**, et qui se **redéploie tout seul à chaque `git push`**.

Comptez **45 à 60 minutes** la première fois, dont 5 à 10 minutes d'attente pendant le build.

---

## Sommaire

- [Ce que l'on construit](#ce-que-lon-construit)
- [Contenu du dossier](#contenu-du-dossier)
- [Prérequis](#prérequis)
- [Fiche des valeurs à collecter](#fiche-des-valeurs-à-collecter)
- [Étape 0 — Comprendre le Dockerfile et le requirements.txt](#étape-0--comprendre-le-dockerfile-et-le-requirementstxt)
- [Étape 1 — Créer le repo GitHub](#étape-1--créer-le-repo-github)
- [Étape 2 — Créer la base PostgreSQL dans Neon](#étape-2--créer-la-base-postgresql-dans-neon)
- [Étape 3 — Créer le bucket S3 et son dossier](#étape-3--créer-le-bucket-s3-et-son-dossier)
- [Étape 4 — Créer l'utilisateur IAM AWS et ses access keys](#étape-4--créer-lutilisateur-iam-aws-et-ses-access-keys)
- [Étape 4 bis (recommandée) — Tester l'image en local](#étape-4-bis-recommandée--tester-limage-en-local)
- [Étape 5 — Ouvrir Cloud Run dans GCP](#étape-5--ouvrir-cloud-run-dans-gcp)
- [Étape 6 — Choisir « Connect repository »](#étape-6--choisir--connect-repository-)
- [Étape 7 — Choisir le mode de création du service](#étape-7--choisir-le-mode-de-création-du-service)
- [Étape 8 — Associer le bon repo GitHub](#étape-8--associer-le-bon-repo-github)
- [Étape 9 — Paramétrer le service](#étape-9--paramétrer-le-service)
- [Étape 10 — Suivre le build et lire les logs](#étape-10--suivre-le-build-et-lire-les-logs)
- [Étape 11 — Récupérer le MLflow tracking URI](#étape-11--récupérer-le-mlflow-tracking-uri)
- [Étape 12 — Tester le serveur](#étape-12--tester-le-serveur)
- [Étape 13 — Utiliser le serveur dans vos projets](#étape-13--utiliser-le-serveur-dans-vos-projets)
- [Mettre à jour le serveur](#mettre-à-jour-le-serveur)
- [Coûts : ce qui est facturé, ce qui ne l'est pas](#coûts--ce-qui-est-facturé-ce-qui-ne-lest-pas)
- [Dépannage](#dépannage)
- [Sécurité : les limites de ce déploiement](#sécurité--les-limites-de-ce-déploiement)
- [Tout supprimer](#tout-supprimer)
- [Annexe — La même chose en ligne de commande](#annexe--la-même-chose-en-ligne-de-commande)
- [Checklist finale](#checklist-finale)

---

## Ce que l'on construit

Un serveur MLflow a besoin de **deux stockages** :

| Stockage           | Ce qu'il contient                                                                     | Ici                                  |
| ------------------ | ------------------------------------------------------------------------------------- | ------------------------------------ |
| **Backend store**  | Les métadonnées : expériences, runs, paramètres, métriques, tags, registre de modèles | PostgreSQL hébergé chez **Neon**     |
| **Artifact store** | Les fichiers : modèles sérialisés, graphiques, CSV, environnements                    | Un dossier dans un bucket **AWS S3** |

Le serveur lui-même est un conteneur Docker qui tourne sur **Cloud Run**. Cloud Run ne garde rien en mémoire entre deux démarrages : c'est exactement pour cela que les deux stockages sont externes.

```mermaid
flowchart LR
    subgraph Poste["Votre poste / notebook / pipeline"]
        client["Client MLflow<br/>mlflow.log_param, log_metric, log_model"]
    end

    subgraph GCP["Google Cloud"]
        cb["Cloud Build<br/>build de l'image"]
        ar["Artifact Registry<br/>stockage de l'image"]
        cr["Cloud Run<br/>mlflow server"]
        sm["Secret Manager<br/>4 secrets"]
    end

    gh["GitHub<br/>Dockerfile + requirements.txt"]
    neon[("Neon PostgreSQL<br/>backend store")]
    s3[("AWS S3<br/>artifact store")]

    gh -- "git push sur main" --> cb --> ar --> cr
    sm -. "variables d'environnement" .-> cr
    client -- "HTTPS : params, métriques" --> cr
    client -- "boto3 : fichiers" --> s3
    cr --> neon
    cr --> s3
```

Deux choses à retenir de ce schéma, parce qu'elles expliquent la plupart des erreurs que vous rencontrerez :

1. **Le client écrit les artefacts directement dans S3**, sans passer par le serveur. Le serveur donne seulement l'adresse (`s3://…`). Conséquence : le poste qui entraîne le modèle a besoin des clés AWS, pas uniquement de l'URL du serveur.
2. **Le serveur ne contient aucun secret dans son image**. Les quatre valeurs sensibles vivent dans Secret Manager et sont injectées au démarrage du conteneur.

Le plan d'ensemble, tel qu'on le déroule en cours :

![Plan du tutoriel](img/00_plan.png)

---

## Contenu du dossier

```
mlflow-gcp/
├── Dockerfile                      # l'image du serveur MLflow
├── requirements.txt                # dépendances Python du serveur
├── .env.example                    # modèle de fichier .env (test local uniquement)
├── .gitignore                      # empêche de pousser .env sur GitHub
├── .dockerignore                   # empêche d'embarquer .env dans l'image
├── test_tracking.py                # script de vérification du serveur déployé
├── aws/
│   └── iam-policy-s3-mlflow.json   # policy IAM minimale pour le bucket
├── img/                            # captures d'écran de ce README
└── README.md
```

Seuls `Dockerfile` et `requirements.txt` sont nécessaires au déploiement. Le reste sert à tester et à comprendre.

---

## Prérequis

| Il vous faut                                                                | Pour quoi faire                               | Remarque                                                                            |
| --------------------------------------------------------------------------- | --------------------------------------------- | ----------------------------------------------------------------------------------- |
| Un compte **GitHub**                                                        | Héberger le Dockerfile, déclencher les builds | `git` installé et configuré sur votre poste                                         |
| Un compte **Neon** ([neon.tech](https://neon.tech))                         | La base PostgreSQL                            | L'offre gratuite suffit                                                             |
| Un compte **AWS**                                                           | Le bucket S3 et l'utilisateur IAM             | Accès à la console S3 et IAM                                                        |
| Un compte **Google Cloud** avec un **projet** et la **facturation activée** | Cloud Run, Cloud Build, Secret Manager        | Sans compte de facturation rattaché au projet, Cloud Run refuse de créer le service |
| **Docker Desktop** (facultatif)                                             | Tester l'image en local avant de déployer     | Étape 4 bis                                                                         |
| **Python 3.11** + `pip`                                                     | Lancer le script de test à la fin             | Étape 12                                                                            |

> **Sur les interfaces.** Les captures GCP de ce tutoriel datent de septembre 2026. Les consoles Neon, AWS et GCP bougent régulièrement : un bouton peut avoir changé de place ou de libellé. Le raisonnement, lui, ne change pas. Quand un libellé ne correspond plus, cherchez la notion (connection string, access key, secret) plutôt que le mot exact.

---

## Fiche des valeurs à collecter

Les étapes 2 à 4 servent à récupérer **quatre valeurs**. Ouvrez un fichier temporaire **hors du repo** (ou un gestionnaire de mots de passe) et notez-les au fur et à mesure : vous les collerez toutes à l'étape 9.

| Nom exact de la variable | D'où elle vient  | À quoi elle ressemble                                                                      |
| ------------------------ | ---------------- | ------------------------------------------------------------------------------------------ |
| `BACKEND_STORE_URI`      | Neon, étape 2    | `postgresql://neondb_owner:xxxx@ep-xxxx.eu-central-1.aws.neon.tech/neondb?sslmode=require` |
| `ARTIFACT_ROOT`          | S3, étape 3      | `s3://nom-de-votre-bucket/mlflow-artifacts/`                                               |
| `AWS_ACCESS_KEY_ID`      | IAM AWS, étape 4 | `AKIA` suivi de 16 caractères                                                              |
| `AWS_SECRET_ACCESS_KEY`  | IAM AWS, étape 4 | 40 caractères                                                                              |

Les noms doivent être respectés **à la lettre, majuscules comprises** : ce sont ceux que le `Dockerfile` et MLflow lisent.

---

## Étape 0 — Comprendre le Dockerfile et le requirements.txt

Les deux fichiers sont fournis. Lisez-les avant de déployer : chaque paramètre que vous saisirez dans Cloud Run correspond à une ligne de ce Dockerfile.

### Le `requirements.txt`

```
mlflow==3.5.0
sqlalchemy>=2.0,<2.1
psycopg2-binary
openpyxl
requests>=2.31.0,<3
boto3
gunicorn
```

| Paquet                             | Rôle                                                                                                                                                                                                                                  |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mlflow==3.5.0`                    | Le serveur. La version est **figée** : un build doit donner la même image aujourd'hui et dans six mois.                                                                                                                               |
| `sqlalchemy>=2.0,<2.1`             | La couche d'accès à la base utilisée par MLflow. La borne `<2.1` n'est pas décorative : avec SQLAlchemy 2.1, MLflow 3.5.0 plante au démarrage (`ImportError: cannot import name 'FallbackAsyncAdaptedQueuePool'`). Ne la retirez pas. |
| `psycopg2-binary`                  | Le driver PostgreSQL. Sans lui, MLflow ne sait pas parler à Neon.                                                                                                                                                                     |
| `boto3`                            | Le SDK AWS. Sans lui, MLflow ne sait pas lire ni écrire dans S3.                                                                                                                                                                      |
| `requests`, `gunicorn`, `openpyxl` | Dépendances utilitaires du serveur.                                                                                                                                                                                                   |

### Le `Dockerfile`, bloc par bloc

```dockerfile
FROM python:3.11
WORKDIR /home/app
```

Image de base Python 3.11 complète. Elle est plus lourde que `python:3.11-slim`, mais elle évite les problèmes de compilation de dépendances.

```dockerfile
RUN apt-get update \
    && apt-get install -y --no-install-recommends nano unzip curl \
    && rm -rf /var/lib/apt/lists/*

RUN curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o "awscliv2.zip"
RUN unzip awscliv2.zip
RUN ./aws/install
```

Outils système et AWS CLI. MLflow n'utilise pas l'AWS CLI (il passe par `boto3`) : elle est là pour pouvoir vérifier l'accès au bucket depuis l'intérieur du conteneur quand on débugge.

```dockerfile
COPY requirements.txt /dependencies/requirements.txt
RUN pip install -r /dependencies/requirements.txt
```

Installation des dépendances Python.

```dockerfile
ENV AWS_ACCESS_KEY_ID=$AWS_ACCESS_KEY_ID
ENV AWS_SECRET_ACCESS_KEY=$AWS_SECRET_ACCESS_KEY
ENV ARTIFACT_ROOT=$ARTIFACT_ROOT
ENV BACKEND_STORE_URI=$BACKEND_STORE_URI
ENV PORT=$PORT
```

**Le point à bien comprendre.** Ces cinq lignes ne mettent aucune valeur dans l'image : au moment du build, ces variables sont vides. Elles servent de **contrat** : elles listent les noms que le conteneur s'attend à trouver dans son environnement quand il démarre. Les valeurs arrivent au runtime :

- sur Cloud Run, les quatre premières viennent des **secrets** (étape 9.6), et `PORT` est fournie **automatiquement** par Cloud Run ;
- en local, elles viennent de `docker run --env-file .env -e PORT=8080`.

C'est ce qui permet de pousser ce Dockerfile dans un repo public sans rien divulguer.

```dockerfile
CMD mlflow server -p $PORT \
    --host 0.0.0.0 \
    --backend-store-uri $BACKEND_STORE_URI \
    --default-artifact-root $ARTIFACT_ROOT \
    --allowed-hosts "*"
```

La commande lancée au démarrage du conteneur :

| Option                    | Pourquoi                                                                                                                                                                                                                                                    |
| ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-p $PORT`                | Cloud Run décide du port et le communique via la variable `PORT`. Le serveur **doit** écouter dessus, sinon Cloud Run considère que le conteneur n'a pas démarré.                                                                                           |
| `--host 0.0.0.0`          | Écoute sur toutes les interfaces réseau. Avec la valeur par défaut (`127.0.0.1`), le serveur ne répondrait qu'à l'intérieur du conteneur.                                                                                                                   |
| `--backend-store-uri`     | Où ranger les métadonnées : la connection string Neon.                                                                                                                                                                                                      |
| `--default-artifact-root` | Où ranger les artefacts : le dossier S3.                                                                                                                                                                                                                    |
| `--allowed-hosts "*"`     | Depuis MLflow 3.5, le serveur rejette les requêtes dont l'en-tête `Host` n'est pas dans une liste autorisée. Derrière Cloud Run, le `Host` est votre URL `….run.app` : sans cette option, toutes les requêtes sont refusées. `"*"` autorise tous les hôtes. |

---

## Étape 1 — Créer le repo GitHub

Cloud Run va construire l'image **à partir de votre repo**. Il faut donc que `Dockerfile` et `requirements.txt` soient à la **racine** d'un repo GitHub, sur la branche `main`.

### 1.1 — Créer le repo sur GitHub

1. Allez sur [github.com/new](https://github.com/new).
2. **Repository name** : `mlflow-gcp`.
3. Visibilité : **Private** ou **Public**, les deux fonctionnent (le repo ne contient aucun secret).
4. Ne cochez **ni** « Add a README », **ni** « Add .gitignore » : le dossier contient déjà les siens.
5. Cliquez sur **Create repository**.

### 1.2 — Pousser le dossier

Dans un terminal, placez-vous dans le dossier `mlflow-gcp` dézippé :

```bash
cd mlflow-gcp

git init
git branch -M main
git add .
git status          # vérifiez la liste : .env ne doit PAS y figurer
git commit -m "Serveur MLflow pour Cloud Run"

git remote add origin https://github.com/<votre-compte>/mlflow-gcp.git
git push -u origin main
```

### 1.3 — Vérifier

Rechargez la page du repo sur GitHub. Vous devez voir `Dockerfile` et `requirements.txt` **à la racine**, sur la branche **`main`**.

> **Si votre branche s'appelle `master`** : soit vous la renommez (`git branch -M main` puis `git push -u origin main`), soit vous adapterez le champ _Branch_ à l'étape 8.4.

---

## Étape 2 — Créer la base PostgreSQL dans Neon

Neon fournit un PostgreSQL managé, avec une offre gratuite qui se met en veille quand la base n'est pas utilisée. C'est adapté à un serveur MLflow de projet.

### 2.1 — Créer le projet

1. Connectez-vous sur [console.neon.tech](https://console.neon.tech).
2. Cliquez sur **New Project** (ou **Create project**).
3. Renseignez :
   - **Project name** : `mlflow`
   - **Postgres version** : laissez la valeur proposée
   - **Cloud provider / Region** : une région **européenne** (par exemple _AWS Europe (Frankfurt)_), pour rester proche de `europe-west1` où tournera Cloud Run
4. Cliquez sur **Create**.

Neon crée automatiquement une base `neondb` et un rôle `neondb_owner`.

### 2.2 — Récupérer la connection string

1. Sur le tableau de bord du projet, cliquez sur **Connect**.
2. Dans la fenêtre qui s'ouvre :
   - **Database** : `neondb`, **Role** : `neondb_owner`
   - **Désactivez « Connection pooling »** : MLflow gère déjà son propre pool de connexions et applique des migrations de schéma au démarrage, ce qui se passe mieux sur une connexion directe.
   - Affichez le mot de passe (**Show password**).
3. Copiez la chaîne complète. Elle a cette forme :

```
postgresql://neondb_owner:MOT_DE_PASSE@ep-xxxx-xxxx.eu-central-1.aws.neon.tech/neondb?sslmode=require
```

4. Notez-la dans votre fiche sous le nom **`BACKEND_STORE_URI`**.

### 2.3 — Points de vigilance

- La chaîne doit commencer par `postgresql://`. Si elle commence par `postgres://`, remplacez le préfixe : SQLAlchemy 2 refuse la forme courte.
- Gardez la fin `?sslmode=require…` : Neon refuse les connexions non chiffrées.
- Copiez la chaîne **seule** : sans le `psql` devant, sans guillemets, sans retour à la ligne à la fin.
- Utilisez une base **dédiée** à MLflow. Au premier démarrage, MLflow y crée une trentaine de tables ; ne le pointez pas sur une base qui contient déjà les tables d'un autre projet.

---

## Étape 3 — Créer le bucket S3 et son dossier

### 3.1 — Créer le bucket

1. Dans la console AWS, ouvrez le service **S3**.
2. Cliquez sur **Create bucket**.
3. Renseignez :
   - **Bucket name** : un nom **unique au monde**, en minuscules, sans espace ni underscore. Par exemple `mlflow-gcp-prenom-nom`.
   - **AWS Region** : par exemple _Europe (Paris) eu-west-3_.
   - **Block all public access** : laissez **coché**. Le bucket reste privé ; seul l'utilisateur IAM de l'étape 4 y aura accès.
   - Le reste : valeurs par défaut.
4. Cliquez sur **Create bucket**.

### 3.2 — Créer le dossier `mlflow-artifacts`

1. Cliquez sur le nom du bucket pour l'ouvrir.
2. Cliquez sur **Create folder**.
3. **Folder name** : `mlflow-artifacts`.
4. Cliquez sur **Create folder**.

### 3.3 — Récupérer le S3 URI

1. Cochez la case du dossier `mlflow-artifacts`.
2. Cliquez sur **Copy S3 URI**.
3. Vous obtenez :

```
s3://mlflow-gcp-prenom-nom/mlflow-artifacts/
```

4. Notez-le dans votre fiche sous le nom **`ARTIFACT_ROOT`**.

> **Attention au format.** Il faut le **S3 URI** (`s3://…`), pas l'_Object URL_ (`https://…amazonaws.com/…`) ni l'ARN (`arn:aws:s3:::…`).

---

## Étape 4 — Créer l'utilisateur IAM AWS et ses access keys

Le serveur MLflow et vos scripts d'entraînement doivent pouvoir écrire dans le bucket. On crée pour cela un **utilisateur technique** qui n'a accès qu'à ce bucket, et on lui génère une paire de clés.

### 4.1 — Créer l'utilisateur

1. Dans la console AWS, ouvrez le service **IAM**.
2. Menu de gauche : **Users** puis **Create user**.
3. **User name** : `mlflow-gcp`.
4. Ne cochez **pas** « Provide user access to the AWS Management Console » : cet utilisateur ne se connecte jamais à la console.
5. Cliquez sur **Next**.

### 4.2 — Lui donner les droits sur le bucket

Sur l'écran **Set permissions**, choisissez **Attach policies directly**. Deux possibilités :

**Option A — la plus simple.** Cherchez `AmazonS3FullAccess`, cochez-la, puis **Next** et **Create user**. L'utilisateur a alors accès à **tous** les buckets du compte. C'est acceptable sur un compte de formation, pas sur un compte d'entreprise.

**Option B — le moindre privilège (recommandée).** L'utilisateur n'a accès qu'au dossier `mlflow-artifacts` de votre bucket.

1. Cliquez sur **Create policy** (un nouvel onglet s'ouvre).
2. Passez en mode **JSON**.
3. Collez le contenu du fichier [`aws/iam-policy-s3-mlflow.json`](aws/iam-policy-s3-mlflow.json), en remplaçant les **deux** occurrences de `NOM-DE-VOTRE-BUCKET` par le nom de votre bucket :

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ListerLeBucket",
      "Effect": "Allow",
      "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
      "Resource": "arn:aws:s3:::NOM-DE-VOTRE-BUCKET"
    },
    {
      "Sid": "LireEcrireLesArtefacts",
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:DeleteObject",
        "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts"
      ],
      "Resource": "arn:aws:s3:::NOM-DE-VOTRE-BUCKET/mlflow-artifacts/*"
    }
  ]
}
```

4. **Next**, donnez-lui le nom `mlflow-gcp-s3-access`, puis **Create policy**.
5. Revenez sur l'onglet de création de l'utilisateur, cliquez sur le bouton de rafraîchissement de la liste, cherchez `mlflow-gcp-s3-access`, cochez-la.
6. **Next** puis **Create user**.

### 4.3 — Créer les access keys

1. Dans **IAM > Users**, cliquez sur `mlflow-gcp`.
2. Onglet **Security credentials**.
3. Section **Access keys** : cliquez sur **Create access key**.
4. Cas d'usage : **Application running outside AWS**, puis **Next**.
5. Description (facultative) : `mlflow cloud run`, puis **Create access key**.
6. Copiez les deux valeurs dans votre fiche :
   - _Access key_ : **`AWS_ACCESS_KEY_ID`**
   - _Secret access key_ : **`AWS_SECRET_ACCESS_KEY`**

> **La secret access key n'est affichée qu'une seule fois.** Si vous fermez la page sans l'avoir copiée, il faut supprimer la clé et en créer une nouvelle. Vous pouvez télécharger le `.csv` par sécurité, mais ne le mettez jamais dans le repo.

À ce stade, votre fiche contient les **quatre valeurs**. Les étapes 0 à 4 sont terminées.

---

## Étape 4 bis (recommandée) — Tester l'image en local

Cette étape est facultative, mais elle fait gagner du temps : un build Cloud Run prend plusieurs minutes, un test local prend trente secondes une fois l'image construite. Si le serveur démarre en local avec vos quatre valeurs, vous savez que **Neon, S3 et les clés sont bons** avant même d'ouvrir GCP.

### Préparer le fichier `.env`

```bash
cp .env.example .env
```

Ouvrez `.env` et remplacez les quatre valeurs par celles de votre fiche. Pas de guillemets, pas d'espace autour du `=`.

### Construire et lancer

```bash
docker build --platform linux/amd64 -t mlflow-gcp .

docker run --rm --platform linux/amd64 \
  --env-file .env \
  -e PORT=8080 \
  -p 8080:8080 \
  mlflow-gcp
```

- `--platform linux/amd64` : indispensable sur un Mac Apple Silicon (M1 à M5), car le Dockerfile télécharge la version x86_64 de l'AWS CLI. C'est aussi l'architecture que Cloud Run utilise.
- `-e PORT=8080` : en local, c'est vous qui jouez le rôle de Cloud Run en fournissant `PORT`.

### Vérifier

Ouvrez [http://localhost:8080](http://localhost:8080) : l'interface MLflow doit s'afficher. Au premier lancement, les logs montrent MLflow en train de créer ses tables dans Neon (lignes `INFO  [alembic.runtime.migration]`).

Arrêtez le conteneur avec `Ctrl + C`.

> Si le conteneur s'arrête tout de suite, l'erreur est dans le terminal. Les deux causes habituelles : connection string mal copiée (`could not translate host name`, `password authentication failed`) ou préfixe `postgres://` au lieu de `postgresql://`.

---

## Étape 5 — Ouvrir Cloud Run dans GCP

1. Connectez-vous sur [console.cloud.google.com](https://console.cloud.google.com).
2. **Vérifiez le projet sélectionné** dans le sélecteur en haut à gauche, à côté du logo Google Cloud. Tout ce que vous allez créer (service, secrets, droits) appartient à ce projet.
3. Dans la barre de recherche du haut, tapez `cloud run` et cliquez sur le résultat **Cloud Run**.

![Recherche de Cloud Run](img/01_recherche_cloud_run.png)

> Tout au long du tutoriel, la console peut vous demander d'**activer une API** (Cloud Run Admin API, Cloud Build API, Artifact Registry API, Secret Manager API). Acceptez à chaque fois en cliquant sur **Enable** : un service GCP ne fonctionne que si son API est activée dans le projet.

---

## Étape 6 — Choisir « Connect repository »

Sur la page **Overview** de Cloud Run, dans le bloc **Deploy a web service**, cliquez sur **Connect repository**.

![Connect repository](img/02_connect_repository.png)

Les deux options de ce bloc correspondent à deux philosophies :

| Option                 | Ce que cela veut dire                                                                                          |
| ---------------------- | -------------------------------------------------------------------------------------------------------------- |
| **Deploy container**   | Vous avez déjà une image construite et poussée dans un registre. Vous gérez vous-même le build et le push.     |
| **Connect repository** | Vous donnez un repo GitHub. GCP construit l'image, la stocke et la déploie, et recommence à chaque `git push`. |

On choisit **Connect repository** : pas de registre à gérer, pas de `docker push`, et le déploiement continu est en place dès le départ.

---

## Étape 7 — Choisir le mode de création du service

Vous arrivez sur l'écran **Create service**.

![Create service : GitHub + Cloud Build](img/03_create_service_github_cloud_build.png)

1. Vérifiez que la carte **GitHub — Continuously deploy from a repository (source or function)** est sélectionnée. _On build à partir d'un repo GitHub._
2. En dessous, sélectionnez **Cloud Build** (« Can deploy from GitHub repositories »), et non _Developer Connect_. Cloud Build demande moins d'autorisations à configurer : c'est le chemin le plus direct.
3. Cliquez sur le bouton bleu **Set up with Cloud Build**.

Un panneau latéral **Set up with Cloud Build** s'ouvre à droite. Il comporte deux parties, _Source repository_ et _Build Configuration_ : c'est l'objet de l'étape 8.

![Panneau Set up with Cloud Build](img/04_set_up_with_cloud_build.png)

---

## Étape 8 — Associer le bon repo GitHub

### 8.1 — Première fois uniquement : connecter GitHub à Google Cloud Build

Si votre compte GitHub n'a jamais été relié à ce projet GCP, le menu **Repository** est vide. Il faut autoriser l'application GitHub **Google Cloud Build** à lire vos repos.

> **Cette connexion ne se fait qu'une fois.** Pour les repos déjà autorisés, vous passerez directement à l'étape 8.2 lors de vos prochains déploiements.

1. Dans le panneau, ouvrez le menu **Repository** et suivez le lien de connexion à GitHub (ou **Manage connected repositories**). Une fenêtre GitHub s'ouvre.
2. GitHub demande où installer **Google Cloud Build** : choisissez votre compte.

![Installer Google Cloud Build sur GitHub](img/05_install_google_cloud_build.png)

3. GitHub vous demande de **confirmer votre identité** (passkey, application d'authentification ou mot de passe).

![Confirmer l'accès GitHub](img/06_github_confirm_access.png)

4. Dans la section **Repository access**, choisissez les repos que Google Cloud Build pourra lire :
   - **All repositories** : tous vos repos, présents et futurs. Pratique, plus large.
   - **Only select repositories** : uniquement ceux que vous cochez. Sélectionnez alors au minimum `mlflow-gcp`.

   À vous de choisir. _Only select repositories_ est le choix le plus propre ; il faudra simplement revenir ici pour ajouter chaque nouveau repo à déployer.

![Choix des repos accessibles](img/07_github_repository_access.png)

5. Cliquez sur **Save** (ou **Install**). Vous revenez dans la console GCP.

### 8.2 — Choisir le repository

De retour dans le panneau **Set up with Cloud Build**, ouvrez le menu **Repository** : vos repos apparaissent. Sélectionnez **`<votre-compte>/mlflow-gcp`**. Le champ _Filter_ permet de chercher par nom.

![Choix du repository](img/08_choix_repository.png)

> Le repo n'apparaît pas ? Cliquez sur **Manage connected repositories** juste en dessous du menu, et ajoutez-le dans la configuration GitHub (étape 8.1, point 4).

### 8.3 — Cocher la case de consentement, puis Next

1. **Cochez la case** « I understand that GitHub content for the selected repositories will be transferred to this GCP project… ». Elle est **obligatoire** : sans elle, le bouton suivant reste inactif. Elle signifie que le contenu du repo est copié dans votre projet GCP pour y être construit.
2. Cliquez sur **Next**.

![Case de consentement et bouton Next](img/09_case_a_cocher_next.png)

### 8.4 — Build Configuration

C'est ici que l'on indique **quelle branche** déclenche un déploiement et **quel fichier** est construit.

![Build Configuration](img/10_build_configuration.png)

| Champ               | Valeur         | Explication                                                                                                                                                                                    |
| ------------------- | -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Branch**          | `^main$`       | Une expression régulière. `^main$` signifie « exactement la branche `main` ». Chaque push sur cette branche déclenchera un build. La console confirme en dessous : _Matches the branch: main_. |
| **Build Type**      | **Dockerfile** | On fournit notre propre Dockerfile. L'autre option (_buildpacks_) laisse Google deviner comment construire l'application : ce n'est pas ce que l'on veut.                                      |
| **Source location** | `/Dockerfile`  | Le chemin du Dockerfile **depuis la racine du repo**. Son dossier sert aussi de contexte de build.                                                                                             |

> **À cette étape, on choisit précisément le chemin vers le fichier à exécuter.** Si votre Dockerfile est dans un sous-dossier, par exemple `mlflow/Dockerfile`, saisissez `/mlflow/Dockerfile`. Une erreur ici donne un build qui échoue en quelques secondes avec _unable to prepare context: unable to evaluate symlinks in Dockerfile path_.

Cliquez sur **Save**. Le panneau se ferme et vous revenez sur l'écran **Create service**.

---

## Étape 9 — Paramétrer le service

Vous êtes de retour sur **Create service**. En haut, le bloc **Source repository** affiche le lien vers votre repo et la mention _A Cloud Build trigger will be created_ : l'étape 8 est bien prise en compte.

![Create service : configuration](img/11_create_service_configure.png)

**Ne cliquez pas encore sur Create.** Il reste neuf réglages à faire, dans l'ordre de la page.

### 9.1 — Service name et Region

![Service name et Region](img/12_service_name_region.png)

| Champ            | Valeur                   | Explication                                                                   |
| ---------------- | ------------------------ | ----------------------------------------------------------------------------- |
| **Service name** | `mlflow-gcp`             | Le nom apparaît dans l'URL finale. Minuscules, chiffres et tirets uniquement. |
| **Region**       | `europe-west1 (Belgium)` | La région où tournera le conteneur.                                           |

> **Choisissez la même région pour tout ce que vous déploierez sur GCP dans ce projet** : ce serveur, une API de prédiction plus tard, et les secrets (étape 9.6). Même région = moins de latence, pas de frais de transfert entre régions, et moins de surprises de configuration.
>
> Le nom du service et la région **ne peuvent pas être modifiés après la création**. Pour en changer, il faut supprimer le service et le recréer.

### 9.2 — Endpoint URL, Authentication, Billing, Service scaling

![URL, authentification, facturation, scaling](img/13_url_auth_billing_scaling.png)

**Endpoint URL.** C'est déjà l'adresse définitive de votre serveur, de la forme `https://mlflow-gcp-<numéro-de-projet>.europe-west1.run.app`. Elle deviendra votre **MLflow tracking URI** (étape 11). Vous pouvez la copier dès maintenant.

**Authentication : `Allow public access`.** Aucune vérification d'identité : toute personne qui a l'URL accède au serveur. C'est le réglage le plus simple à notre niveau sur GCP, et celui qui permet à vos scripts de logger sans configuration supplémentaire. Ses limites sont détaillées dans la section [Sécurité](#sécurité--les-limites-de-ce-déploiement).

**Billing : `Request-based`. Très important.**

| Mode               | Ce qui est facturé                                                                                                                                 |
| ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Request-based**  | Uniquement le temps pendant lequel le conteneur **traite des requêtes**. Entre deux requêtes, le CPU est bridé et rien n'est facturé.              |
| **Instance-based** | Toute la **durée de vie de l'instance**, qu'elle travaille ou non. Combiné à un minimum d'une instance, c'est une machine facturée 24 h/24, 7 j/7. |

Un serveur MLflow ne fait rien entre deux requêtes : `Request-based` est le bon choix.

**Service scaling : `Auto scaling`, minimum `0`, maximum `1`.**

| Champ                           | Valeur | Explication                                                                                                                                                                                                                                                      |
| ------------------------------- | ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Minimum number of instances** | `0`    | Quand personne n'utilise le serveur, Cloud Run l'éteint complètement : **zéro instance, zéro coût**. La contrepartie est le _cold start_ : la première requête après une période d'inactivité attend le redémarrage du conteneur (voir [Dépannage](#dépannage)). |
| **Maximum number of instances** | `1`    | Plafonne la facture, et évite que plusieurs instances démarrent en même temps et lancent chacune les migrations de la base. Une instance suffit largement pour une équipe projet.                                                                                |

### 9.3 — Ingress, puis déplier « Containers, Networking, Security »

![Ingress et section Containers](img/14_ingress_containers.png)

1. **Ingress : `All`** (« Allow direct access to your service from the internet »). Votre poste doit pouvoir joindre le serveur depuis internet. `Internal` le rendrait accessible uniquement depuis le réseau privé du projet.
2. Cliquez sur la ligne **Containers, Networking, Security** pour la déplier. Tout le reste du paramétrage se trouve dedans.

### 9.4 — Container port

Dans l'onglet **Containers**, bloc **Edit Container** :

![Container port](img/15_container_port.png)

**Container port : `8080`.** Laissez la valeur par défaut.

C'est le lien avec le Dockerfile : Cloud Run envoie les requêtes sur ce port **et** le communique au conteneur dans la variable d'environnement `PORT`. Notre commande de démarrage fait `mlflow server -p $PORT` : le serveur écoute donc exactement là où Cloud Run l'attend.

> **Ne créez jamais vous-même une variable `PORT`** dans Cloud Run : c'est une variable réservée, la console la refuse. Elle est déduite de ce champ.

Cliquez ensuite sur l'onglet **Variables & Secrets**, juste en dessous.

![Onglet Variables & Secrets](img/16_variables_secrets_reference.png)

Vous y voyez deux sections :

| Section                                      | Usage                                                                                                                        |
| -------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| **Environment variables**                    | Valeurs en clair, visibles par toute personne ayant accès au service. Pour de la configuration non sensible.                 |
| **Secrets exposed as environment variables** | Valeurs stockées chiffrées dans **Secret Manager**, injectées dans le conteneur au démarrage. Pour tout ce qui est sensible. |

Nos quatre valeurs contiennent un mot de passe de base de données et des clés AWS : elles vont toutes dans **Secrets**. Mais avant de les créer, il faut donner au service le droit de les lire.

### 9.5 — Donner à Cloud Run le droit de lire les secrets (dans un nouvel onglet)

**Pourquoi.** Un service Cloud Run s'exécute sous l'identité d'un **compte de service**. Par défaut, c'est le _Compute Engine default service account_, dont l'adresse est `<numéro-de-projet>-compute@developer.gserviceaccount.com`. Ce compte n'a pas, par défaut, le droit de lire le contenu des secrets. Sans ce droit, le déploiement échoue avec _Permission denied on secret_.

**Faites cette manipulation dans un nouvel onglet**, pour ne pas perdre le formulaire Cloud Run en cours.

1. Dans la barre de recherche du haut, tapez `iam`. Sur le résultat **IAM** (_Product page · IAM & Admin_), faites **clic droit > Ouvrir dans un nouvel onglet**.

![Recherche IAM](img/17_iam_recherche.png)

2. Dans la liste des _principals_, repérez la ligne dont le nom est **Compute Engine default service account** (adresse en `…-compute@developer.gserviceaccount.com`) et cochez sa case.

![Sélection du compte de service](img/18_iam_selection_compte_service.png)

3. Cliquez sur le **crayon** au bout de la ligne (_Edit principal_).

![Crayon d'édition](img/19_iam_crayon_edition.png)

4. Le panneau **Edit access** s'ouvre et liste les rôles actuels du compte. Descendez en bas de la liste.

![Panneau Edit access](img/20_iam_edit_access.png)

5. Cliquez sur **+ Add another role**. Dans le champ de recherche, tapez `secret`, puis choisissez **Secret Manager Secret Accessor** (« Allows accessing the payload of secrets »).

![Ajout du rôle Secret Manager Secret Accessor](img/21_iam_add_role_secret_accessor.png)

Ne confondez pas avec les deux rôles voisins :

| Rôle                               | Ce qu'il permet                                                              |
| ---------------------------------- | ---------------------------------------------------------------------------- |
| **Secret Manager Secret Accessor** | Lire la **valeur** des secrets. C'est celui qu'il nous faut.                 |
| Secret Manager Viewer              | Voir que les secrets existent, sans pouvoir lire leur valeur. Insuffisant.   |
| Secret Manager Admin               | Créer, modifier, supprimer les secrets. Beaucoup trop large pour un service. |

6. Vérifiez que le rôle apparaît dans la liste, puis cliquez sur **Save**.

![Rôle ajouté et Save](img/22_iam_role_save.png)

7. Fermez cet onglet et **revenez sur l'onglet Cloud Run**.

> **Le compte de service n'apparaît pas dans la liste ?** Cliquez sur **Grant access**, collez son adresse dans _New principals_ (le numéro de projet est visible dans l'_Endpoint URL_ de l'étape 9.2 et sur la page d'accueil de la console), choisissez le rôle **Secret Manager Secret Accessor**, puis **Save**.

### 9.6 — Créer et référencer les quatre secrets

De retour dans l'onglet **Variables & Secrets** du formulaire Cloud Run, cliquez sur **+ Reference a secret**. Une ligne à trois champs apparaît.

![Ligne de secret : Name, Secret, Version](img/23_secret_ligne_name_secret.png)

| Champ       | Ce que c'est                                                                                                                    |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------- |
| **Name**    | Le nom de la **variable d'environnement** que le conteneur va lire. Il doit correspondre **exactement** à un nom du Dockerfile. |
| **Secret**  | Le **secret stocké** dans GCP Secret Manager, qui contient la valeur.                                                           |
| **Version** | Quelle version du secret utiliser. Un secret peut avoir plusieurs versions successives.                                         |

Par convention, on donne **le même nom** à la variable et au secret : on s'y retrouve plus facilement.

On déroule la procédure complète pour le premier secret, **`ARTIFACT_ROOT`**.

**a) Saisir le nom de la variable.** Dans **Name 1**, tapez `ARTIFACT_ROOT`.

**b) Créer le secret.** Ouvrez le menu **Secret**, puis cliquez sur **Create new secret** en bas de la liste.

![Create new secret](img/24_secret_create_new.png)

**c) Remplir la fenêtre Create Secret.**

![Fenêtre Create Secret](img/25_secret_details.png)

- **Name** : `ARTIFACT_ROOT`. Nommez le secret de façon à le reconnaître.
- **Secret value** : collez la valeur depuis votre fiche, ici `s3://nom-de-votre-bucket/mlflow-artifacts/`.

> **Collez la valeur seule** : pas d'espace avant ou après, pas de retour à la ligne final, pas de guillemets. Un caractère en trop dans un secret donne une erreur de connexion difficile à diagnostiquer.

**d) Choisir la région du secret.** Descendez dans la fenêtre jusqu'à **Replication policy**.

![Replication policy](img/26_secret_replication_region.png)

- Cochez **Manually manage locations for this secret**.
- Dans **Location(s)**, sélectionnez **la même région que votre service** : `europe-west1`.

Par défaut, Google réplique le secret où il veut. En choisissant la région du service, vous savez où vos données sont stockées et vous évitez les blocages si une politique de localisation des ressources est active sur le projet. Ce choix **ne peut plus être modifié** après la création du secret.

**e) Cliquer sur Create Secret.** La fenêtre se ferme.

**f) Sélectionner le secret.** De retour sur la ligne, ouvrez le menu **Secret** et choisissez `ARTIFACT_ROOT`.

![Sélection du secret](img/27_secret_selection.png)

**g) Choisir la version.** Dans **Version 1**, choisissez **`latest`**.

![Version latest](img/28_secret_version_latest.png)

`latest` désigne toujours la version la plus récente du secret : si vous changez la valeur plus tard, il suffira de redéployer pour qu'elle soit prise en compte. `1` figerait la première version.

**h) Recommencer pour les trois autres.** Cliquez sur **+ Reference a secret** et répétez les points a) à g) pour chaque ligne :

| Name (variable lue par le conteneur) | Secret                  | Valeur à coller                              | Version  |
| ------------------------------------ | ----------------------- | -------------------------------------------- | -------- |
| `ARTIFACT_ROOT`                      | `ARTIFACT_ROOT`         | `s3://nom-de-votre-bucket/mlflow-artifacts/` | `latest` |
| `AWS_ACCESS_KEY_ID`                  | `AWS_ACCESS_KEY_ID`     | l'access key de l'étape 4                    | `latest` |
| `AWS_SECRET_ACCESS_KEY`              | `AWS_SECRET_ACCESS_KEY` | la secret access key de l'étape 4            | `latest` |
| `BACKEND_STORE_URI`                  | `BACKEND_STORE_URI`     | la connection string Neon de l'étape 2       | `latest` |

**Pour le cas d'usage MLflow, vous devez obtenir exactement ceci :**

![Les quatre secrets](img/29_les_4_secrets.png)

Contrôle avant de continuer : quatre lignes, les quatre noms sans faute de frappe, quatre fois `latest`. Une variable manquante ou mal orthographiée fait planter le conteneur au démarrage.

### 9.7 — Revision scaling

Toujours dans la section **Containers**, descendez jusqu'à **Revision scaling**.

![Revision scaling](img/30_revision_scaling.png)

| Champ                           | Valeur |
| ------------------------------- | ------ |
| **Minimum number of instances** | `0`    |
| **Maximum number of instances** | `1`    |

C'est le même réglage qu'à l'étape 9.2, mais au niveau de la **révision** (une révision est une version déployée du service). Vérifiez que les deux niveaux sont cohérents : c'est ce qui contrôle les coûts.

### 9.8 — Resources : mémoire et CPU

Remontez et cliquez sur l'onglet **Settings** (à gauche de _Variables & Secrets_).

![Onglet Settings](img/31_onglet_settings.png)

Descendez jusqu'à **Resources**. Les valeurs par défaut sont `512 MiB` de mémoire et `1` CPU. Pour MLflow, passez à :

![Resources : 2 GiB et 2 CPU](img/32_resources_memoire_cpu.png)

| Champ      | Valeur par défaut | Valeur pour MLflow |
| ---------- | ----------------- | ------------------ |
| **Memory** | 512 MiB           | **2 GiB**          |
| **CPU**    | 1                 | **2**              |

Avec 512 MiB, le serveur MLflow manque de mémoire dès le démarrage : le conteneur est tué et les logs affichent _Memory limit exceeded_. Avec 2 GiB et 2 CPU, il démarre confortablement et le cold start est plus court. Comme la facturation est à la requête et que le minimum d'instances est à 0, ces ressources ne coûtent que lorsque le serveur est utilisé.

### 9.9 — Récapitulatif, puis Create

Relisez la page de haut en bas avant de valider :

| Réglage           | Valeur attendue                                                   |
| ----------------- | ----------------------------------------------------------------- |
| Source repository | `<votre-compte>/mlflow-gcp`, branche `^main$`, `/Dockerfile`      |
| Service name      | `mlflow-gcp`                                                      |
| Region            | `europe-west1 (Belgium)`                                          |
| Authentication    | Allow public access                                               |
| Billing           | Request-based                                                     |
| Service scaling   | Auto scaling, min `0`, max `1`                                    |
| Ingress           | All                                                               |
| Container port    | `8080`                                                            |
| Secrets           | 4 lignes, version `latest`                                        |
| Revision scaling  | min `0`, max `1`                                                  |
| Memory / CPU      | `2 GiB` / `2`                                                     |
| Rôle IAM          | _Secret Manager Secret Accessor_ sur le compte de service Compute |

Tout est bon : cliquez sur **Create**, tout en bas de la page.

![Bouton Create](img/33_create.png)

---

## Étape 10 — Suivre le build et lire les logs

Vous arrivez sur la page **Service details** du service `mlflow-gcp`. Le bloc **Creating service** montre trois étapes :

| Étape                                      | Signification                                                                              |
| ------------------------------------------ | ------------------------------------------------------------------------------------------ |
| **Creating service**                       | Le service Cloud Run est déclaré.                                                          |
| **Creating Cloud Build trigger**           | Le déclencheur « un push sur `main` lance un build » est créé.                             |
| **Building and deploying from repository** | Le premier build est en cours. C'est l'étape longue : **5 à 10 minutes** la première fois. |

![Service details et logs de build](img/34_build_logs.png)

### Le réflexe à prendre : lire les logs

Sur la ligne _Building and deploying from repository_, cliquez sur le lien **(see logs)**. Vous arrivez sur la page **Build details** de Cloud Build, qui déroule trois étapes :

| Étape Cloud Build | Ce qu'elle fait                                                                  | En cas d'échec, cherchez…                                                                        |
| ----------------- | -------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| **0: Build**      | `docker build` de votre Dockerfile                                               | Une erreur dans le Dockerfile ou le `requirements.txt` (paquet introuvable, conflit de versions) |
| **1: Push**       | Envoi de l'image dans Artifact Registry                                          | Rare : API Artifact Registry non activée                                                         |
| **2: Deploy**     | `gcloud run services update` : création de la révision et démarrage du conteneur | Un problème de droits sur les secrets ou un conteneur qui ne démarre pas                         |

Il existe **deux endroits** où lire des logs, et ils ne racontent pas la même chose :

| Où                                         | Ce que vous y trouvez                                               | Quand y aller                                                          |
| ------------------------------------------ | ------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| Lien **(see logs)** → Cloud Build          | Les logs du **build**, du **push** et du **déploiement**            | L'image ne se construit pas, ou le déploiement échoue                  |
| Onglet **Observability > Logs** du service | Les logs du **conteneur qui tourne** : la sortie de `mlflow server` | Le build est vert mais le service ne répond pas ou renvoie des erreurs |

Quand les trois étapes sont vertes et qu'une coche verte apparaît à côté du nom du service, le serveur est en ligne.

---

## Étape 11 — Récupérer le MLflow tracking URI

Le **tracking URI** est l'adresse que vos scripts utilisent pour parler au serveur. C'est tout simplement l'URL du service Cloud Run.

1. Dans le menu de gauche de Cloud Run, cliquez sur **Services**. Votre service `mlflow-gcp` apparaît avec une coche verte, le type de déploiement _Repository_ et l'authentification _Public access_.

![Liste des services](img/35_liste_services.png)

2. Cliquez sur son nom. En haut de la page **Service details**, à côté du nom, copiez l'**URL**.

![Le MLflow tracking URI](img/36_tracking_uri.png)

Cette URL, de la forme `https://mlflow-gcp-<numéro-de-projet>.europe-west1.run.app`, est votre **`MLFLOW_TRACKING_URI`**.

Ouvrez-la dans un navigateur : l'interface MLflow doit s'afficher. La première ouverture peut prendre **10 à 30 secondes** (démarrage du conteneur, réveil de la base Neon, et création des tables MLflow au tout premier lancement).

---

## Étape 12 — Tester le serveur

Voir l'interface s'afficher prouve que le serveur tourne et qu'il parle à Neon. Cela ne prouve **pas** que S3 fonctionne : les artefacts ne sont écrits que lorsqu'un client en envoie. Le script `test_tracking.py` vérifie les deux moitiés.

### 12.1 — Installer le client

```bash
pip install "mlflow==3.5.0" boto3
```

Utilisez la **même version majeure** de MLflow côté client et côté serveur. La même version exacte est le plus sûr.

### 12.2 — Définir les variables d'environnement

macOS / Linux :

```bash
export MLFLOW_TRACKING_URI="https://mlflow-gcp-<numéro-de-projet>.europe-west1.run.app"
export AWS_ACCESS_KEY_ID="AKIA..."
export AWS_SECRET_ACCESS_KEY="..."
```

Windows (PowerShell) :

```powershell
$env:MLFLOW_TRACKING_URI = "https://mlflow-gcp-<numéro-de-projet>.europe-west1.run.app"
$env:AWS_ACCESS_KEY_ID = "AKIA..."
$env:AWS_SECRET_ACCESS_KEY = "..."
```

Pas de `/` à la fin de l'URL.

> **Pourquoi les clés AWS côté client ?** Rappelez-vous le schéma du début : le client envoie les artefacts **directement dans S3**. Le serveur lui indique seulement où les déposer. Sans les clés, les paramètres et les métriques passent, mais `log_artifact` et `log_model` échouent avec `NoCredentialsError`.

### 12.3 — Lancer le test

```bash
python test_tracking.py
```

Résultat attendu :

```
Tracking URI : https://mlflow-gcp-xxxxxxxxxxxx.europe-west1.run.app
[OK] Backend store  : run 3f2a… créé, param + métrique enregistrés
[OK] Artifact store : fichier envoyé vers s3://nom-de-votre-bucket/mlflow-artifacts/1/3f2a…/artifacts
🏃 View run hello-cloud-run at: https://mlflow-gcp-xxxxxxxxxxxx.europe-west1.run.app/#/experiments/1/runs/3f2a…
🧪 View experiment at: https://mlflow-gcp-xxxxxxxxxxxx.europe-west1.run.app/#/experiments/1
[OK] Relecture      : artefacts du run = ['hello.txt']

Tout est bon. Ouvrez https://mlflow-gcp-xxxxxxxxxxxx.europe-west1.run.app : l'expérience 'smoke-test-cloud-run' doit apparaître.
```

### 12.4 — Vérifier aux trois endroits

| Où                                 | Ce que vous devez voir                                                                                                                            |
| ---------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Interface MLflow** (votre URL)   | L'expérience `smoke-test-cloud-run`, un run `hello-cloud-run`, le paramètre `alpha`, la métrique `rmse`, et `hello.txt` dans l'onglet _Artifacts_ |
| **Console S3**                     | Dans `mlflow-artifacts/`, un dossier numéroté (l'identifiant de l'expérience) contenant le run et `hello.txt`                                     |
| **Console Neon** (onglet _Tables_) | Les tables `experiments`, `runs`, `params`, `metrics`… remplies                                                                                   |

Si les trois sont bons, votre serveur MLflow est opérationnel de bout en bout.

---

## Étape 13 — Utiliser le serveur dans vos projets

### Dans un script d'entraînement

```python
import mlflow

mlflow.set_tracking_uri("https://mlflow-gcp-<numéro-de-projet>.europe-west1.run.app")
mlflow.set_experiment("mon-projet")

with mlflow.start_run():
    mlflow.log_param("n_estimators", 200)
    mlflow.log_metric("accuracy", 0.93)
    mlflow.sklearn.log_model(model, name="model")
```

Si la variable d'environnement `MLFLOW_TRACKING_URI` est définie, la ligne `set_tracking_uri` est inutile : MLflow la lit tout seul. C'est la méthode à préférer, parce que le même code tourne alors en local, en CI et en production sans modification.

### Les variables du « runtime env »

Tout environnement qui **logge** vers ce serveur ou qui **charge un modèle** depuis ce serveur a besoin de ces trois variables :

| Variable                | Valeur                      |
| ----------------------- | --------------------------- |
| `MLFLOW_TRACKING_URI`   | L'URL du service Cloud Run  |
| `AWS_ACCESS_KEY_ID`     | La clé de l'utilisateur IAM |
| `AWS_SECRET_ACCESS_KEY` | Son secret                  |

Où les définir selon le contexte :

| Contexte               | Où mettre les variables                                                            |
| ---------------------- | ---------------------------------------------------------------------------------- |
| Poste local            | Un fichier `.env` **hors Git**, chargé avec `python-dotenv` ou `export`            |
| Conteneur Docker local | `docker run --env-file .env …`                                                     |
| GitHub Actions         | _Settings > Secrets and variables > Actions_, puis `env:` dans le workflow         |
| Airflow                | _Admin > Variables_ ou _Connections_, ou les variables d'environnement des workers |
| Une API sur Cloud Run  | Exactement comme à l'étape 9.6 : trois secrets référencés, dans la **même région** |

Pour le dernier cas, vous comprenez maintenant pourquoi on insiste sur la région unique : votre API de prédiction réutilisera les secrets `AWS_ACCESS_KEY_ID` et `AWS_SECRET_ACCESS_KEY` déjà créés, et il suffira d'ajouter un secret `MLFLOW_TRACKING_URI`.

---

## Mettre à jour le serveur

### Changer le code (Dockerfile ou requirements.txt)

Rien à faire dans GCP : poussez sur `main`.

```bash
git add .
git commit -m "Mise à jour de MLflow"
git push
```

Le déclencheur Cloud Build créé à l'étape 9 lance un nouveau build, puis déploie une nouvelle **révision**. Suivez-le dans **Cloud Build > History**, ou via le lien _Build History_ de la page du service. L'ancienne révision continue de servir les requêtes jusqu'à ce que la nouvelle soit prête : il n'y a pas d'interruption.

> **Avant de changer la version de MLflow**, sachez qu'une nouvelle version peut modifier le schéma de la base. Si le serveur refuse de démarrer après une montée de version avec un message du type _Detected out-of-date database schema_, il faut exécuter `mlflow db upgrade <BACKEND_STORE_URI>` une fois, depuis un poste qui a la nouvelle version installée.

### Changer un réglage (mémoire, scaling, variable)

Page du service, bouton **Edit & deploy new revision**. Vous retrouvez les mêmes onglets qu'à l'étape 9.

### Changer la valeur d'un secret (rotation de clé AWS, nouveau mot de passe Neon)

1. Ouvrez **Secret Manager** dans la console, cliquez sur le secret concerné.
2. **+ New version**, collez la nouvelle valeur, **Add new version**.
3. Revenez sur le service Cloud Run et faites **Edit & deploy new revision** puis **Deploy**, sans rien changer.

Le point 3 est nécessaire : un secret exposé en variable d'environnement est lu **au démarrage de l'instance**. Une instance déjà en route garde l'ancienne valeur.

---

## Coûts : ce qui est facturé, ce qui ne l'est pas

Avec les réglages de ce tutoriel, le coût d'un serveur MLflow de projet est en pratique nul ou de quelques centimes par mois. Voici pourquoi, et où regarder.

| Service               | Ce qui est facturé                                | Avec nos réglages                                                                                                                                    |
| --------------------- | ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Cloud Run**         | CPU et mémoire pendant le traitement des requêtes | Minimum 0 instance + _Request-based_ : rien quand le serveur est inactif. Cloud Run inclut un quota gratuit mensuel.                                 |
| **Cloud Build**       | Les minutes de build                              | Un quota gratuit quotidien couvre largement quelques builds par jour.                                                                                |
| **Artifact Registry** | Le stockage des images                            | Chaque build ajoute une image d'environ 1,5 Go. Au-delà d'un petit quota gratuit, le stockage est facturé : pensez à supprimer les anciennes images. |
| **Secret Manager**    | Les versions de secrets actives et les accès      | Quelques secrets restent dans le quota gratuit.                                                                                                      |
| **Neon**              | Offre gratuite                                    | La base se met en veille quand elle n'est pas utilisée.                                                                                              |
| **S3**                | Le stockage et les requêtes                       | Quelques centimes tant que vous ne stockez pas des gigaoctets de modèles.                                                                            |

Les trois réglages qui protègent votre facture sont **Billing = Request-based**, **Minimum instances = 0** et **Maximum instances = 1**. Si un seul des trois est mal positionné, vérifiez-le en priorité.

> Les quotas gratuits et les tarifs évoluent : consultez les pages de tarification de chaque service pour les chiffres à jour. Dans GCP, créez une **alerte de budget** (_Billing > Budgets & alerts_) à quelques euros : vous recevrez un e-mail bien avant qu'une erreur de configuration ne coûte cher.

**Nettoyer les anciennes images.** Dans la console, ouvrez **Artifact Registry**, puis le dépôt `cloud-run-source-deploy`, puis le dossier de votre service : supprimez les images qui ne correspondent plus à la révision en service.

---

## Dépannage

Commencez toujours par déterminer **quelle étape** échoue : le build (logs Cloud Build) ou le conteneur (onglet _Observability > Logs_ du service).

### Le build échoue

| Symptôme                                                                     | Cause probable                              | Correction                                                                                                         |
| ---------------------------------------------------------------------------- | ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| Échec en quelques secondes, _unable to evaluate symlinks in Dockerfile path_ | Le chemin du Dockerfile est faux            | Étape 8.4 : vérifiez **Source location**. Le Dockerfile doit être là où vous l'avez indiqué, sur la bonne branche. |
| Aucun build ne se lance après un `git push`                                  | Le push n'est pas sur la branche surveillée | Vérifiez la branche (`git branch`) et l'expression `^main$` du déclencheur (**Cloud Build > Triggers**).           |
| Erreur pendant `pip install`                                                 | Paquet introuvable ou conflit de versions   | Lisez les dernières lignes du log de l'étape _0: Build_, corrigez `requirements.txt`, repoussez.                   |
| _API … has not been used in project … or it is disabled_                     | Une API n'est pas activée                   | Suivez le lien fourni dans le message et cliquez sur **Enable**, puis relancez le build.                           |

### Le déploiement échoue

| Symptôme                                                                                                                    | Cause probable                                                                                   | Correction                                                                                      |
| --------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------- |
| _Permission denied on secret … for Revision service account …-compute@developer.gserviceaccount.com_                        | Le rôle _Secret Manager Secret Accessor_ manque                                                  | Étape 9.5. Puis **Edit & deploy new revision > Deploy**.                                        |
| _The user-provided container failed to start and listen on the port defined provided by the PORT=8080 environment variable_ | Le conteneur a planté avant d'écouter sur le port. Ce message est un **symptôme**, pas la cause. | Ouvrez **Observability > Logs** : la vraie erreur est juste au-dessus. Voir le tableau suivant. |
| _Secret … was not found_ ou _version not found_                                                                             | Le secret a été supprimé ou n'a aucune version active                                            | Vérifiez dans **Secret Manager** que le secret existe et contient une version _Enabled_.        |

### Le conteneur démarre mal (logs du service)

| Message dans les logs                                                                           | Cause probable                                                                                                                            | Correction                                                                                  |
| ----------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| `Memory limit of 512 MiB exceeded`                                                              | Mémoire insuffisante                                                                                                                      | Étape 9.8 : passez à **2 GiB**.                                                             |
| `got unsupported URI 'postgres://…'` suivi de `Supported URI schemes are: […, 'postgresql', …]` | La chaîne commence par `postgres://`                                                                                                      | Nouvelle version du secret `BACKEND_STORE_URI` commençant par `postgresql://`.              |
| `could not translate host name` / `password authentication failed`                              | Connection string mal copiée, tronquée, ou avec un espace ou un retour à la ligne                                                         | Recopiez-la depuis Neon et créez une nouvelle version du secret.                            |
| `Error: Got unexpected extra argument (…)` ou `Option '--…' requires an argument`               | Une des variables est **vide** : nom mal orthographié à l'étape 9.6. La commande `mlflow server` se retrouve avec une option sans valeur. | Corrigez le champ **Name** de la ligne concernée. Les noms doivent être ceux du Dockerfile. |
| `Invalid value for '--port' / '-p': '--host' is not a valid integer`                            | `PORT` est vide                                                                                                                           | N'arrive pas sur Cloud Run. En local, ajoutez `-e PORT=8080`.                               |

### Le serveur tourne mais quelque chose ne marche pas

| Symptôme                                                                                                         | Cause probable                                                                                          | Correction                                                                                                                                 |
| ---------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| La première requête est très lente, ou le client affiche des _retries_ avant de réussir                          | **Cold start** : le conteneur était éteint, et la base Neon en veille                                   | Normal avec un minimum de 0 instance. Ouvrez l'interface dans le navigateur avant de lancer un entraînement pour « réveiller » le serveur. |
| Erreur 403 dès la page d'accueil, avec le message _Invalid Host header - possible DNS rebinding attack detected_ | L'option `--allowed-hosts` manque dans la commande                                                      | Vérifiez la dernière ligne du Dockerfile, repoussez.                                                                                       |
| Le navigateur affiche _Error: Forbidden — Your client does not have permission to get URL_                       | L'authentification n'est pas sur _Allow public access_                                                  | Page du service, onglet **Security** : sélectionnez _Allow public access_.                                                                 |
| Côté client : `botocore.exceptions.NoCredentialsError: Unable to locate credentials`                             | Les clés AWS ne sont pas définies **sur le poste client**                                               | Étape 12.2.                                                                                                                                |
| Côté client : `AccessDenied` sur `PutObject`                                                                     | La policy IAM ne couvre pas le bon bucket ou le bon dossier                                             | Étape 4.2 : vérifiez les deux `Resource` de la policy.                                                                                     |
| Les paramètres et métriques apparaissent, mais l'onglet _Artifacts_ de l'interface est vide ou en erreur         | Les clés AWS **du serveur** sont fausses (secrets) alors que celles du client sont bonnes, ou l'inverse | Comparez les valeurs des secrets et celles de votre poste avec la fiche.                                                                   |
| Une expérience créée avant un changement de `ARTIFACT_ROOT` écrit toujours dans l'ancien dossier                 | L'emplacement des artefacts est fixé **à la création de l'expérience**                                  | Créez une nouvelle expérience.                                                                                                             |

---

## Sécurité : les limites de ce déploiement

Ce déploiement est conçu pour un projet de formation. Il est honnête d'en connaître les limites avant de le reproduire en entreprise.

**Le serveur est ouvert.** Avec _Allow public access_, toute personne qui connaît l'URL peut lire vos expériences, en créer et en supprimer. L'URL n'est pas devinable facilement, mais ce n'est pas une protection. Conséquences pratiques :

- ne loggez **jamais** de donnée personnelle ou confidentielle sur ce serveur ;
- ne partagez pas l'URL publiquement (README d'un repo public, capture d'écran sur LinkedIn).

**Les clés AWS sont distribuées aux clients.** Chaque poste qui logge des artefacts détient les clés de l'utilisateur IAM. C'est pour cela que l'option B de l'étape 4.2 limite ces clés à un seul dossier d'un seul bucket.

**Pour aller plus loin :**

| Amélioration                            | Principe                                                                                                                                                                                                                                                                                                   |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Authentification IAM de Cloud Run**   | Passer le service en _Require authentication_, donner le rôle _Cloud Run Invoker_ aux personnes autorisées, et fournir côté client un jeton d'identité : `export MLFLOW_TRACKING_TOKEN=$(gcloud auth print-identity-token)`. L'interface web n'est alors plus accessible directement depuis un navigateur. |
| **Authentification intégrée de MLflow** | Lancer le serveur avec `--app-name basic-auth` pour imposer un identifiant et un mot de passe.                                                                                                                                                                                                             |
| **Ne plus distribuer les clés AWS**     | Lancer le serveur avec `--artifacts-destination` à la place de `--default-artifact-root` : les artefacts transitent alors par le serveur, et seul le serveur détient les clés. Contrepartie : les gros modèles passent par Cloud Run, qui limite la taille des requêtes.                                   |
| **Un compte de service dédié**          | Créer un compte de service réservé à ce service, avec le seul rôle _Secret Manager Secret Accessor_ sur les quatre secrets, au lieu d'utiliser le compte Compute par défaut qui a des droits larges sur le projet.                                                                                         |
| **Tout rester sur GCP**                 | Remplacer S3 par un bucket Cloud Storage (`gs://…`) et Neon par Cloud SQL : plus de clés AWS à gérer, l'authentification passe par le compte de service.                                                                                                                                                   |

---

## Tout supprimer

Quand le projet est terminé, supprimez les ressources dans cet ordre.

| Où                               | Quoi supprimer                                                                                                |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| **GCP > Cloud Run > Services**   | Cochez `mlflow-gcp`, puis **Delete**                                                                          |
| **GCP > Cloud Build > Triggers** | Le déclencheur associé au repo `mlflow-gcp` (il n'est pas supprimé avec le service)                           |
| **GCP > Artifact Registry**      | Le dossier d'images du service dans le dépôt `cloud-run-source-deploy`                                        |
| **GCP > Secret Manager**         | Les quatre secrets                                                                                            |
| **AWS > IAM > Users**            | Les access keys de `mlflow-gcp`, puis l'utilisateur                                                           |
| **AWS > S3**                     | Videz le bucket (**Empty**), puis supprimez-le (**Delete**)                                                   |
| **Neon**                         | _Settings > Delete project_                                                                                   |
| **GitHub**                       | _Settings > Applications > Google Cloud Build > Configure_, pour retirer l'accès au repo si vous le souhaitez |

---

## Annexe — La même chose en ligne de commande

Une fois la manipulation comprise dans la console, voici l'équivalent avec la CLI `gcloud` pour les parties IAM et secrets. C'est ce que vous utiliserez pour automatiser.

```bash
# Variables de travail
PROJECT_ID="mon-projet"
REGION="europe-west1"
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format="value(projectNumber)")

gcloud config set project "$PROJECT_ID"

# Activer les API nécessaires
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com

# Étape 9.5 : droit de lecture des secrets pour le compte de service de Cloud Run
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/secretmanager.secretAccessor"

# Étape 9.6 : création des quatre secrets dans la région du service
# printf '%s' évite d'ajouter un retour à la ligne à la fin de la valeur
printf '%s' "s3://nom-de-votre-bucket/mlflow-artifacts/" | \
  gcloud secrets create ARTIFACT_ROOT --data-file=- \
  --replication-policy=user-managed --locations="$REGION"

printf '%s' "AKIA..." | \
  gcloud secrets create AWS_ACCESS_KEY_ID --data-file=- \
  --replication-policy=user-managed --locations="$REGION"

printf '%s' "..." | \
  gcloud secrets create AWS_SECRET_ACCESS_KEY --data-file=- \
  --replication-policy=user-managed --locations="$REGION"

printf '%s' "postgresql://..." | \
  gcloud secrets create BACKEND_STORE_URI --data-file=- \
  --replication-policy=user-managed --locations="$REGION"

# Vérifier
gcloud secrets list

# Lire les logs du conteneur depuis le terminal
gcloud run services logs read mlflow-gcp --region "$REGION" --limit 50

# Récupérer l'URL du service
gcloud run services describe mlflow-gcp --region "$REGION" --format="value(status.url)"
```

> Les valeurs tapées dans un terminal restent dans l'historique du shell. Sur une machine partagée, préférez `--data-file=chemin/vers/un/fichier` avec un fichier que vous supprimez ensuite.

---

## Checklist finale

- [ ] `Dockerfile` et `requirements.txt` sont à la racine du repo GitHub, sur `main`
- [ ] Le fichier `.env` n'est **pas** dans le repo
- [ ] La base Neon existe, la connection string commence par `postgresql://`
- [ ] Le bucket S3 existe, avec son dossier `mlflow-artifacts`
- [ ] L'utilisateur IAM existe, avec ses access keys et des droits limités au bucket
- [ ] Le compte de service Compute a le rôle _Secret Manager Secret Accessor_
- [ ] Les quatre secrets existent dans `europe-west1` et sont référencés en version `latest`
- [ ] Billing _Request-based_, instances min `0` / max `1`, mémoire `2 GiB`, CPU `2`
- [ ] Le build Cloud Build est vert sur ses trois étapes
- [ ] L'URL du service affiche l'interface MLflow
- [ ] `python test_tracking.py` affiche trois `[OK]`
- [ ] Le fichier `hello.txt` est visible dans S3 et dans l'onglet _Artifacts_ de MLflow
- [ ] Une alerte de budget est configurée dans GCP
