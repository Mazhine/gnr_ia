<#
.SYNOPSIS
    Lanceur de taches du projet MaintiDoc.

.DESCRIPTION
    Point d'entree unique pour les operations courantes. Volontairement en
    PowerShell : make et just ne sont pas installes sur la machine de
    developpement, et installer un outil de plus pour quatre commandes n'a
    aucun interet.

.EXAMPLE
    .\tasks.ps1 check
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Task = "help"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = $PSScriptRoot
$env:PYTHONPATH = Join-Path $ProjectRoot "src"

if ($env:MAINTIDOC_PYTHON) {
    $Python = $env:MAINTIDOC_PYTHON
} else {
    $Python = Join-Path $env:LOCALAPPDATA "maintidoc\venv\Scripts\python.exe"
}

if (-not (Test-Path $Python)) {
    Write-Error "Environnement introuvable : $Python`nLancer : .\tasks.ps1 setup"
}

Set-Location $ProjectRoot

$tasks = @{
    help         = {
        @"
Taches disponibles :

  setup        Cree l'environnement virtuel hors du depot et installe les dependances
  check        Verifie Python, CUDA, Docker et l'espace disque
  test         Lance pytest
  lint         Lance ruff et mypy
  format       Formate le code avec ruff
  corpus       Regenere les 40 documents du corpus et l'inventaire
  corpus-check Verifie le corpus produit (fichiers, mesures, quotas, contradictions)
  diagrammes   Regenere les figures du rapport (docs/diagrammes)
  rapport      Regenere le rapport PDF a partir de l'inventaire
  livrable     Assemble le ZIP du livrable 1 (lien lu dans git origin)
  ingest       Ingere le corpus puis reconstruit l'index (Qdrant)
  eval         Evalue les 20 questions (texte seul vs texte + images)
  api          Lance l'API FastAPI sur 127.0.0.1:8000
  ui           Lance l'interface Streamlit sur 127.0.0.1:8501
  mcp          Lance le serveur MCP de maintenance sur 127.0.0.1:8765
  eval-reponses Evalue les 20 questions en reponses sourcees et verifiees
  demo-l3      Deroule la demonstration L3 en processus (sans serveur)
  gen-dataset  Genere les triplets et splits d'adaptation du reranker (phase 6)
  entrainer-reranker  Entraine l'adaptateur LoRA et journalise le run dans MLflow
  eval-reranker Compare sans reranker / origine / adapte sur le split test
  gen-scenarios Regenere les 150 scenarios d'evaluation (phase 7)
  eval-scenarios Execute les 150 scenarios (cache de recherche puis execution sous 10 Gio)
  livrable-l2  Assemble le ZIP du livrable 2
  infra-up     Demarre Qdrant, PostgreSQL, MinIO et MLflow (Docker Desktop requis)
  infra-down   Arrete l'infrastructure
"@
    }

    setup        = {
        # $Python vaut <home>\venv\Scripts\python.exe : deux remontees donnent <home>\venv
        $venv = Split-Path (Split-Path $Python)
        uv venv $venv --python 3.12
        uv pip install --python $Python -e ".[gpu]"
        uv pip install --python $Python ruff mypy pytest pytest-cov
        Write-Host "Environnement pret : $Python"
    }

    check        = { & $Python "scripts\check_env.py" }

    test         = { & $Python -m pytest }

    lint         = {
        & $Python -m ruff check .
        & $Python -m mypy
    }

    format       = { & $Python -m ruff format . ; & $Python -m ruff check --fix . }

    # --clean : le corpus est integralement reproductible, un fichier orphelin
    # signale un document retire du catalogue sans nettoyage.
    corpus       = { & $Python -m scripts.gen_corpus --clean }

    "corpus-check" = { & $Python -m scripts.gen_corpus.verifier }

    diagrammes   = { & $Python -m scripts.gen_diagrammes }

    # Le rapport lit corpus/inventaire.csv : il doit etre regenere apres toute
    # modification du corpus, sinon les chiffres affiches divergent du disque.
    rapport      = { & $Python -m scripts.gen_rapport }

    # Le lien GitHub est lu dans le remonte git : l'archive ne peut pas partir
    # avec un lien vide.
    livrable     = { & $Python -m scripts.build_livrable }

    ingest       = { & $Python -m scripts.ingest --corpus corpus/ }

    eval         = { & $Python -m scripts.evaluer_recherche }

    api          = {
        & $Python -m uvicorn maintidoc.api.app:creer_app --factory --host 127.0.0.1 --port 8000
    }

    ui           = {
        & $Python -m streamlit run src/maintidoc/ui/streamlit_app.py --server.port 8501
    }

    mcp          = {
        & $Python -m uvicorn maintidoc.mcp_serveur.serveur:app --host 127.0.0.1 --port 8765
    }

    "eval-reponses" = { & $Python -m scripts.evaluer_reponses }

    "demo-l3"    = { & $Python -m scripts.demo_l3 }

    "gen-dataset" = { & $Python -m scripts.gen_dataset_reranker }

    "entrainer-reranker" = { & $Python -m scripts.entrainer_reranker }

    "eval-reranker" = { & $Python -m scripts.evaluer_reranker }

    "gen-scenarios" = { & $Python -m scripts.gen_scenarios }

    "eval-scenarios" = {
        & $Python -m scripts.evaluer_scenarios --phase cache
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & $Python -m scripts.evaluer_scenarios --phase exec
    }

    "livrable-l2" = { & $Python -m scripts.build_livrable_l2 }

    "infra-up"   = { docker compose up -d }

    "infra-down" = { docker compose down }
}

if (-not $tasks.ContainsKey($Task)) {
    Write-Host "Tache inconnue : $Task`n"
    & $tasks["help"]
    exit 1
}

& $tasks[$Task]
