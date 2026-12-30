"""Dataset export worker; stores upstream data only in the external runtime root."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--suite", required=True)
    parser.add_argument("--limit", type=int, required=True)
    args = parser.parse_args()
    suite = args.suite
    directory = args.root / "datasets" / suite
    directory.mkdir(parents=True, exist_ok=True)
    if suite.startswith("evalplus-"):
        from evalplus.data.humaneval import _ready_human_eval_plus_path
        from evalplus.data.mbpp import _ready_mbpp_plus_path

        source = Path(
            _ready_human_eval_plus_path()
            if suite.endswith("humaneval")
            else _ready_mbpp_plus_path()
        )
        rows = [
            json.loads(line) for line in source.read_text().splitlines() if line.strip()
        ]
        # The scorer requires its complete official test dataset; generation
        # and scoring still select only the explicitly configured task IDs.
        official = directory / "official.jsonl"
        shutil.copyfile(source, official)
        chosen = rows[: args.limit]
        revision = hashlib.sha256(official.read_bytes()).hexdigest()
        dataset_id = "EvalPlus-0.3.1"
        id_key = "task_id"
    else:
        from datasets import load_dataset
        from huggingface_hub import HfApi, HfFileSystem, hf_hub_download

        definitions = {
            "longbench": ("THUDM/LongBench-v2", "train", "_id"),
            "longmemeval": ("xiaowu0162/longmemeval-cleaned", "train", "question_id"),
            "livecodebench": (
                "livecodebench/code_generation_lite",
                "test",
                "question_id",
            ),
            "swe-bench-verified": (
                "princeton-nlp/SWE-bench_Verified",
                "test",
                "instance_id",
            ),
            "swe-bench-lite": ("princeton-nlp/SWE-bench_Lite", "test", "instance_id"),
        }
        dataset_id, split, id_key = definitions[suite]
        info = HfApi().dataset_info(dataset_id)
        revision = info.sha
        if not revision:
            raise ValueError("dataset source returned no immutable revision")
        if suite == "longmemeval":
            # Oracle is a small official diagnostic split, explicitly labeled.
            filename = "longmemeval_oracle.json"
            path = hf_hub_download(
                dataset_id, filename, repo_type="dataset", revision=revision
            )
            chosen = json.loads(Path(path).read_text())[: args.limit]
            dataset_id += "/longmemeval_oracle.json"
        elif suite == "livecodebench":
            # Read the release's JSONL directly; datasets>=4 intentionally no
            # longer executes the repository's legacy Python dataset script.
            filename = "test6.jsonl"
            chosen = []
            with HfFileSystem().open(
                f"datasets/{dataset_id}@{revision}/{filename}", "rt"
            ) as file:
                for _ in range(args.limit):
                    line = file.readline(64 * 1024 * 1024 + 1)
                    if not line:
                        break
                    if len(line) > 64 * 1024 * 1024:
                        raise ValueError(
                            "official dataset record exceeds the explicit 64 MiB preparation cap"
                        )
                    chosen.append(json.loads(line))
            dataset_id += "/release_v6"
        else:
            data = load_dataset(
                dataset_id, split=split, revision=revision, streaming=True
            )
            chosen = list(data.take(args.limit))
    path = directory / "data.json"
    path.write_text(json.dumps(chosen, ensure_ascii=False))
    manifest = {
        "suite": suite,
        "source": dataset_id,
        "revision": revision,
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "task_ids": [str(r[id_key]) for r in chosen],
        "count": len(chosen),
        "scope": "bounded_initial_subset",
        "live_evaluation": "NOT_RUN",
    }
    if suite.startswith("evalplus-"):
        manifest["evalplus_data"] = str(official)
    temp = directory / "manifest.json.part"
    temp.write_text(json.dumps(manifest, indent=2))
    temp.replace(directory / "manifest.json")


if __name__ == "__main__":
    main()
