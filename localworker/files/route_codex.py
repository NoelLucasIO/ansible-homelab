"""Migrate known Codex clients in place. Refuse unknown layouts before writing."""
import argparse
import os
from pathlib import Path
import stat
import tempfile


def change(text, before, after):
    if text.count(after) == 1 and before not in text:
        return text
    if text.count(before) != 1 or after in text:
        raise ValueError(f"Unexpected Codex source around {before[:24]!r}")
    return text.replace(before, after)


def migrate(name, text):
    web = name == "webui.py"
    chat = name != "ingest.py"
    old = 'EMBED_URL = "http://127.0.0.1:8081/v1/embeddings"'
    imports = 'from llama_endpoint import EMBED_URL, EMBED_MODEL'
    if chat:
        old += '\nCHAT_URL = "http://127.0.0.1:8080/v1/chat/completions"'
        imports += ', CHAT_URL, CHAT_MODEL, chat_options'
    text = change(text, old, imports)
    if web:
        legacy = 'EMBED_MODEL = "nomic-embed-text-v1.5:Q8_0"\nCHAT_MODEL = "Qwen3-8B:Q5_K_M"\n'
        text = text.replace(legacy, "")
        if "EMBED_MODEL =" in text or "CHAT_MODEL =" in text:
            raise ValueError("Unexpected model overrides in webui.py")
    value = "text" if chat else "texts"
    text = change(text, 'json={"input": ' + value + '}',
                  'json={"model": EMBED_MODEL, "input": ' + value + '}')
    if chat:
        flag = "req.think" if web else "think"
        text = change(text, '"chat_template_kwargs": {"enable_thinking": ' + flag + '},',
                      '"model": CHAT_MODEL,\n' + (' ' * (16 if web else 8)) +
                      '"chat_template_kwargs": chat_options(' + flag + '),')
    compile(text, name, 'exec')
    return text


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    edits = {}
    for filename in ("ingest.py", "ask.py", "webui.py"):
        path = args.directory / filename
        if path.is_symlink():
            raise ValueError(f"Refusing to replace a symlink: {path}")
        source = path.read_text()
        result = migrate(filename, source)
        if result != source:
            edits[path] = result
    for path, result in edits.items():
        if args.apply:
            with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
                tmp.write(result)
            try:
                os.chmod(tmp.name, stat.S_IMODE(path.stat().st_mode))
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        print(f"RAG_CLIENT_CHANGED={path.name}")


if __name__ == "__main__":
    main()
