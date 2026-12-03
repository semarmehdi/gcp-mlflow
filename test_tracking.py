"""
Smoke test du serveur MLflow déployé sur Cloud Run.

Ce script vérifie les DEUX moitiés du serveur :
  1. le backend store (Postgres / Neon)  -> on logge un paramètre et une métrique
  2. l'artifact store (S3)               -> on logge un fichier puis on le relit

Variables d'environnement attendues (voir étape 12 du README) :
  MLFLOW_TRACKING_URI     URL du service Cloud Run (https://....run.app)
  AWS_ACCESS_KEY_ID       clés de l'utilisateur IAM : le CLIENT écrit les artefacts
  AWS_SECRET_ACCESS_KEY   directement dans S3, il lui faut donc les clés aussi

Usage :
  pip install "mlflow==3.5.0" boto3
  python test_tracking.py
"""

import os
import sys
import tempfile

import mlflow

EXPERIMENT_NAME = "smoke-test-cloud-run"

# --- 0. Vérification des variables d'environnement ---------------------------
tracking_uri = os.environ.get("MLFLOW_TRACKING_URI")
if not tracking_uri:
    sys.exit("MLFLOW_TRACKING_URI n'est pas définie : export MLFLOW_TRACKING_URI=https://....run.app")

for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
    if not os.environ.get(var):
        print(f"[attention] {var} n'est pas définie : l'envoi de l'artefact vers S3 va probablement échouer.")

mlflow.set_tracking_uri(tracking_uri)
print(f"Tracking URI : {mlflow.get_tracking_uri()}")

# --- 1. Backend store : expérience + run + param + métrique ------------------
mlflow.set_experiment(EXPERIMENT_NAME)

with mlflow.start_run(run_name="hello-cloud-run") as run:
    mlflow.log_param("alpha", 0.5)
    mlflow.log_metric("rmse", 0.42)
    print(f"[OK] Backend store  : run {run.info.run_id} créé, param + métrique enregistrés")

    # --- 2. Artifact store : on envoie un petit fichier texte -----------------
    with tempfile.TemporaryDirectory() as tmp_dir:
        file_path = os.path.join(tmp_dir, "hello.txt")
        with open(file_path, "w") as f:
            f.write("Hello depuis le smoke test MLflow / Cloud Run\n")
        mlflow.log_artifact(file_path)

    print(f"[OK] Artifact store : fichier envoyé vers {run.info.artifact_uri}")

# --- 3. Relecture : on vérifie que l'artefact est bien listé ------------------
artifacts = [a.path for a in mlflow.artifacts.list_artifacts(run_id=run.info.run_id)]
if "hello.txt" not in artifacts:
    sys.exit(f"[ERREUR] hello.txt introuvable dans les artefacts du run : {artifacts}")

print(f"[OK] Relecture      : artefacts du run = {artifacts}")
print()
print(f"Tout est bon. Ouvrez {tracking_uri} : l'expérience '{EXPERIMENT_NAME}' doit apparaître.")
