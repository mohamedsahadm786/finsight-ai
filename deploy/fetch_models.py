"""
Download the trained model files FinSight needs from a public Google Drive
folder (the project's models/ folder), skipping what the server doesn't use.

Runs inside a throwaway python container (see server_deploy.sh):
    python fetch_models.py <drive_folder_id> <output_dir>

Downloaded:
    finbert-sentiment/   fine-tuned FinBERT (Agent 3)
    finbert-breach/      fine-tuned FinBERT (Agent 4)
    credit_risk_model.pkl, medians.json, tier_thresholds.json  (Agent 5)
Skipped:
    llama-finance-adapter/, *.gguf (Llama runs through the API on this server),
    training checkpoints and optimizer state.
"""

import os
import sys
import time

import gdown

TOP_LEVEL_FILES = {"credit_risk_model.pkl", "medians.json", "tier_thresholds.json"}
MODEL_DIRS = ("finbert-sentiment/", "finbert-breach/")
SKIP_NAMES = {"optimizer.pt", "scheduler.pt", "rng_state.pth", "scaler.pt", ".gitkeep"}


def wanted(path: str) -> bool:
    path = path.replace("\\", "/")
    name = path.rsplit("/", 1)[-1]
    if name in SKIP_NAMES or "/checkpoint-" in f"/{path}":
        return False
    return path in TOP_LEVEL_FILES or path.startswith(MODEL_DIRS)


def download_with_retries(file_id: str, dest: str, attempts: int = 4) -> bool:
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    for attempt in range(1, attempts + 1):
        try:
            result = gdown.download(id=file_id, output=dest, quiet=False)
            if result and os.path.getsize(dest) > 0:
                return True
        except Exception as e:  # network hiccups, Drive rate limits
            print(f"    attempt {attempt} failed: {e}", file=sys.stderr)
        time.sleep(5 * attempt)
    return False


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: fetch_models.py <drive_folder_id> <output_dir>", file=sys.stderr)
        return 2
    folder_id, out_dir = sys.argv[1], sys.argv[2]

    listing = None
    for attempt in range(1, 4):
        listing = gdown.download_folder(
            id=folder_id, output=out_dir, skip_download=True, quiet=False, remaining_ok=True
        )
        if listing:
            break
        print(f"  could not list the Drive folder (attempt {attempt}); retrying...", file=sys.stderr)
        time.sleep(10)
    if not listing:
        print("ERROR: could not read the Google Drive folder. Is it shared as "
              "'Anyone with the link'?", file=sys.stderr)
        return 1

    todo = [f for f in listing if wanted(f.path)]
    print(f"\n{len(todo)} of {len(listing)} files are needed on this server.\n")
    failed = []
    for f in todo:
        dest = os.path.join(out_dir, f.path)
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            print(f"  already have {f.path}")
            continue
        print(f"  downloading {f.path}")
        if not download_with_retries(f.id, dest):
            failed.append(f.path)

    if failed:
        print("\nERROR: these files did not download:\n  " + "\n  ".join(failed), file=sys.stderr)
        return 1
    print("\nAll model files downloaded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
