from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET_APP = ROOT / "target_app"
HIDDEN_TESTS = ROOT / "hidden_tests"
TASKS_DIR = ROOT / "tasks"
RUNS_DIR = ROOT / "runs"
TOOLBOX_IMAGE = "bugbench-toolbox:latest"
JWT_SECRET = "bugbench-secret"

# Files that define the deployment. The agent may read them, but every deploy
# (during the episode and at grading) uses the pristine copies, so only code
# under app/ can change the outcome.
INFRA_FILES = ("docker-compose.yml", "Dockerfile", "requirements.txt")
