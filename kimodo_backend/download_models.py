"""Download everything Kimodo needs into the Hugging Face cache, ahead of
the first Generate. Run with the Kimodo environment's Python (Aran Tools'
installer does this). Uses the token saved by `hf auth login` / the
installer.

    python download_models.py --model kimodo-soma-rp

Prints one "STEP <n>/<total> <what>" line per download, so the installer
can show where it is.
"""

import argparse
import sys

# What Kimodo's LLM2Vec text encoder loads (kimodo/model/load_model.py):
# the gated Llama 3 base model plus two small LLM2Vec adapters.
TEXT_ENCODER_REPOS = [
    ("meta-llama/Meta-Llama-3-8B-Instruct", ["original/*"]),  # skip the duplicate .pth weights
    ("McGill-NLP/LLM2Vec-Meta-Llama-3-8B-Instruct-mntp", None),
    ("McGill-NLP/LLM2Vec-Meta-Llama-3-8B-Instruct-mntp-supervised", None),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="kimodo-soma-rp")
    args = ap.parse_args()

    from huggingface_hub import snapshot_download
    from kimodo.model.load_model import MODEL_NAMES
    from kimodo.model.registry import resolve_model_name

    short = resolve_model_name(args.model, "Kimodo")
    jobs = [(MODEL_NAMES[short], None)] + TEXT_ENCODER_REPOS
    for i, (repo, ignore) in enumerate(jobs, 1):
        print(f"STEP {i}/{len(jobs)} {repo}", flush=True)
        snapshot_download(repo_id=repo, ignore_patterns=ignore)
    print("ALL DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
