"""Load the pinned Horizon classifier and inspect all overlapping token windows."""

import argparse
import hashlib
import math
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from issue_gate import GuardUnavailable


MODEL_REVISION = "0c8139d109994806ff404b5b693ad5d63629b9ba"
MODEL_URL = f"https://huggingface.co/Horizon-Labs/prompt-injection-guard-small/resolve/{MODEL_REVISION}"
ASSETS = {
    "tokenizer.json": "f90a8f9bb9f8e1dc73296a6c838548018f8a9a1d7ee19a2b0240aa47cf629fa5",
    "onnx/model_quantized.onnx": "5e4511b71f5010358ea714c3dd829187f3c11f3dbbf7f59bf5746b74ed804ef7",
}
WINDOW_TOKENS = 2048
OVERLAP_TOKENS = 256


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_models(directory):
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as temporary:
        for remote, digest in ASSETS.items():
            target = directory / Path(remote).name
            if not target.is_file() or sha256(target) != digest:
                downloaded = Path(temporary) / target.name
                subprocess.run([
                    "curl", "-fsSL", "--retry", "2", "--max-time", "180",
                    "-o", str(downloaded), f"{MODEL_URL}/{remote}?download=true",
                ], check=True)
                if sha256(downloaded) != digest:
                    raise ValueError(f"Unexpected checksum for {target.name}.")
                downloaded.replace(target)
            print(f"Horizon {target.name} checksum OK")


class HorizonGuard:
    def __init__(self, directory):
        try:
            import numpy
            import onnxruntime
            from tokenizers import Tokenizer

            self.numpy = numpy
            self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
            self.tokenizer.enable_truncation(max_length=WINDOW_TOKENS, stride=OVERLAP_TOKENS)
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 2
            self.session = onnxruntime.InferenceSession(
                str(directory / "model_quantized.onnx"),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except Exception as error:
            # Native runtime and Rust tokenizer failures use different exception types.
            raise GuardUnavailable from error

    def assess(self, event):
        """Return the highest injection probability and how many windows were evaluated."""
        try:
            # The pinned tokenizer applies the model's own normalization to a copy.
            encoding = self.tokenizer.encode(f"{event.title}\n\n{event.body}")
            windows = [encoding, *encoding.overflowing]
            score = max(self.score_window(window) for window in windows)
        except Exception as error:
            raise GuardUnavailable from error
        return score, len(windows)

    def score_window(self, window):
        values = {
            "input_ids": self.numpy.asarray([window.ids], dtype=self.numpy.int64),
            "attention_mask": self.numpy.asarray([window.attention_mask], dtype=self.numpy.int64),
        }
        # The pinned model labels logit 0 SAFE and logit 1 INJECTION.
        safe, injection = (float(logit) for logit in self.session.run(["logits"], values)[0][0])
        if not math.isfinite(safe) or not math.isfinite(injection):
            raise ValueError("Non-finite detector result.")
        peak = max(safe, injection)
        supported = math.exp(safe - peak)
        suspect = math.exp(injection - peak)
        return suspect / (suspect + supported)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Download and verify the pinned Horizon model files.")
    parser.add_argument("directory", type=Path)
    download_models(parser.parse_args().directory)
