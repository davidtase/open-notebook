"""F4 spike b: NLI candidates on CPU. Metrics only."""

import json
import os
import statistics
import sys
import time

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

D = os.path.dirname(os.path.abspath(__file__))
torch.set_num_threads(int(os.environ.get("EMBED_THREADS", "32")))
pairs = json.load(open("/app/open-notebook/e2e/fixtures/f4_nli_pairs.json"))
prem = json.load(open(f"{D}/premises.json"))
model_id = sys.argv[1]
MAXLEN = int(sys.argv[2]) if len(sys.argv) > 2 else 512


def auroc(pos, neg):
    n = 0.0
    for p in pos:
        for q in neg:
            n += 1.0 if p > q else 0.5 if p == q else 0.0
    return n / (len(pos) * len(neg))


def best_bal(pos, neg):
    best = (0.0, 0.5)
    for t in sorted(set(pos + neg)):
        tpr = sum(p >= t for p in pos) / len(pos)
        tnr = sum(q < t for q in neg) / len(neg)
        b = (tpr + tnr) / 2
        if b > best[0]:
            best = (b, t)
    return best


def bal_at(pos, neg, t):
    return (
        sum(p >= t for p in pos) / len(pos) + sum(q < t for q in neg) / len(neg)
    ) / 2


def _rss():
    for line in open("/proc/self/status"):
        if line.startswith("VmRSS"):
            return int(line.split()[1]) * 1024


rss0 = _rss()
tok = AutoTokenizer.from_pretrained(model_id)
model = AutoModelForSequenceClassification.from_pretrained(
    model_id, dtype=torch.float32
).eval()
lab = {i: lb.lower() for i, lb in model.config.id2label.items()}
ie = [i for i, lb in lab.items() if lb.startswith("entail")][0]
ic = [i for i, lb in lab.items() if lb.startswith("contra")][0]


@torch.inference_mode()
def score(batch, bs=16):
    out = []
    for i in range(0, len(batch), bs):
        sub = batch[i : i + bs]
        enc = tok(
            [p for p, _ in sub],
            [h for _, h in sub],
            truncation="only_first",
            max_length=MAXLEN,
            padding=True,
            return_tensors="pt",
        )
        out += torch.softmax(model(**enc).logits, -1).tolist()
    return out


X = [(prem[p["chunk_id"]], p["hypothesis"]) for p in pairs]
probs = score(X)
rss1 = _rss()
pe = [p[ie] for p in probs]
pc = [p[ic] for p in probs]


def split(sel):
    pos = [pe[i] for i, p in enumerate(pairs) if sel(p) and p["label"] == "entailed"]
    neg = [pe[i] for i, p in enumerate(pairs) if sel(p) and p["label"] != "entailed"]
    return pos, neg


pos, neg = split(lambda p: True)
b, t = best_bal(pos, neg)
epos, eneg = split(lambda p: p["lang"] == "es")
contra_idx = [i for i, p in enumerate(pairs) if p["label"] == "contradicted"]
contra_recall_argmax = sum(
    max(range(len(probs[i])), key=lambda k: probs[i][k]) == ic for i in contra_idx
) / len(contra_idx)
# contradiction threshold: pc among contradicted vs pc among entailed+unsupported
cpos = [pc[i] for i in contra_idx]
cneg = [pc[i] for i, p in enumerate(pairs) if p["label"] != "contradicted"]
cb, ct = best_bal(cpos, cneg)
lat = []
batch48 = X[:48]
for _ in range(5):
    t0 = time.perf_counter()
    score(batch48)
    lat.append(time.perf_counter() - t0)
lat.sort()
res = {
    "model": model_id,
    "max_len": MAXLEN,
    "auroc": round(auroc(pos, neg), 3),
    "bal_acc_best": round(b, 3),
    "tau_entail": round(t, 3),
    "bal_acc_at_0.5": round(bal_at(pos, neg, 0.5), 3),
    "es_auroc": round(auroc(epos, eneg), 3),
    "es_bal_at_tau": round(bal_at(epos, eneg, t), 3),
    "es_bal_best": round(best_bal(epos, eneg)[0], 3),
    "en_bal_at_tau": round(bal_at(*split(lambda p: p["lang"] == "en"), t), 3),
    "contra_recall_argmax": round(contra_recall_argmax, 3),
    "contra_bal_best": round(cb, 3),
    "tau_contra": round(ct, 3),
    "lat48_p50_s": round(statistics.median(lat), 2),
    "lat48_p95_s": round(lat[-1], 2),
    "rss_delta_gb": round((rss1 - rss0) / 1e9, 2),
}
print(json.dumps(res))
