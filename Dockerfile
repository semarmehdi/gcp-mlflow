# ---------------------------------------------------------------------------
# Serveur MLflow pour GCP Cloud Run
# Backend store  : PostgreSQL (Neon)   -> variable BACKEND_STORE_URI
# Artifact store : dossier S3          -> variable ARTIFACT_ROOT
# ---------------------------------------------------------------------------
FROM python:3.11

WORKDIR /home/app

# Petits utilitaires système (nano pour débugger dans le conteneur, unzip + curl
# pour installer l'AWS CLI juste en dessous)
RUN apt-get update \
    && apt-get install -y --no-install-recommends nano unzip curl \
    && rm -rf /var/lib/apt/lists/*

# AWS CLI v2 : pratique pour vérifier l'accès au bucket depuis le conteneur
# (aws s3 ls ...). MLflow lui-même n'en a pas besoin : il passe par boto3.
RUN curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o "awscliv2.zip"
RUN unzip awscliv2.zip
RUN ./aws/install

# Dépendances Python (copiées avant le reste pour profiter du cache Docker)
COPY requirements.txt /dependencies/requirements.txt
RUN pip install -r /dependencies/requirements.txt

# Les 5 variables lues par le conteneur AU DÉMARRAGE.
# Ces lignes ne contiennent AUCUNE valeur : elles documentent les noms attendus.
# Les valeurs sont injectées au runtime :
#   - sur Cloud Run  : par les secrets (étape 9.6 du README) et par Cloud Run pour PORT
#   - en local       : par `docker run --env-file .env -e PORT=8080`
ENV AWS_ACCESS_KEY_ID=$AWS_ACCESS_KEY_ID
ENV AWS_SECRET_ACCESS_KEY=$AWS_SECRET_ACCESS_KEY
ENV ARTIFACT_ROOT=$ARTIFACT_ROOT
ENV BACKEND_STORE_URI=$BACKEND_STORE_URI
ENV PORT=$PORT

EXPOSE $PORT

# --host 0.0.0.0     : écouter sur toutes les interfaces (obligatoire dans un conteneur)
# -p $PORT           : Cloud Run impose le port via la variable PORT (8080 par défaut)
# --allowed-hosts    : MLflow >= 3.5 refuse les requêtes dont l'en-tête Host n'est pas
#                      autorisé ; derrière Cloud Run le Host est l'URL *.run.app
CMD mlflow server -p $PORT \
    --host 0.0.0.0 \
    --backend-store-uri $BACKEND_STORE_URI \
    --default-artifact-root $ARTIFACT_ROOT \
    --allowed-hosts "*"
