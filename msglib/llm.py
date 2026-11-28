"""Local model calls. Large-model chat goes through the live translator's queue when configured,
so the one loaded model is shared and never evicted; embeddings go straight to Ollama."""

import ollama

AGENT, BULK = 2, 3   # queue priorities on the translator server (live translations are 0 and 1)


def chat_client(cfg, priority: int) -> ollama.Client:
    gpu = cfg["gpu"]
    if gpu.get("url"):
        return ollama.Client(host=gpu["url"], headers={"X-Token": gpu.get("token", ""), "X-Priority": str(priority)},
                             timeout=300)
    return ollama.Client(host=cfg["ollama"]["url"], timeout=300)


def chat(cfg, messages, *, model: str, temperature: float, priority: int, tools=None, stream=False):
    return chat_client(cfg, priority).chat(
        model=model, messages=messages, tools=tools, stream=stream, think=False, keep_alive=-1,
        options={"temperature": temperature, "num_ctx": cfg["models"]["num_ctx"]})


def embed(cfg, texts: list[str]) -> list[list[float]]:
    client = ollama.Client(host=cfg["ollama"]["url"], timeout=300)
    return client.embed(model=cfg["models"]["embed"], input=texts, keep_alive="10m").embeddings
