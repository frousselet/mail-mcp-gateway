"""Writes the tiny embedding model the tests run with ONNX Runtime.

    python tests/data/tiny_embedder/make.py   (needs the onnx package)

A word-level tokenizer and an embedding table: the "model" averages the
vectors of the words it reads, and the words of a topic share a direction, in
French and in English, so that "retard d'avion" lands next to "flight
delayed". Small enough to keep in the repository, real enough to go through
the same engine, process and pooling as the shipped model.
"""

import json
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper
from tokenizers import Tokenizer, normalizers, pre_tokenizers
from tokenizers.models import WordLevel

HERE = Path(__file__).parent
DIMENSIONS = 8
TOPICS = [
    ["flight", "avion", "vol", "retard", "delayed", "delay", "plane"],
    ["facture", "invoice", "payer", "montant", "electricite", "edf", "bill"],
    ["colis", "parcel", "livraison", "delivery", "package", "relais"],
    ["anniversaire", "birthday", "fete", "party", "diner"],
    ["reunion", "meeting", "copropriete", "assemblee", "syndic"],
]
COMMON = [
    "le", "la", "de", "d", "votre", "your", "the", "a", "is", "has", "been", "by",
    "du", "est", "query", "passage", ":", "'", ",", ".",
]

vocab = {"[UNK]": 0}
table = [np.zeros(DIMENSIONS, np.float32)]
for topic, words in enumerate(TOPICS):
    for word in words:
        vector = np.zeros(DIMENSIONS, np.float32)
        vector[topic] = 1.0
        vector[DIMENSIONS - 1] = 0.1
        vocab[word] = len(table)
        table.append(vector)
for word in COMMON:
    vector = np.zeros(DIMENSIONS, np.float32)
    vector[DIMENSIONS - 1] = 0.05
    vocab[word] = len(table)
    table.append(vector)

tokenizer = Tokenizer(WordLevel(vocab, unk_token="[UNK]"))
tokenizer.normalizer = normalizers.Sequence(
    [normalizers.NFD(), normalizers.StripAccents(), normalizers.Lowercase()]
)
tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
tokenizer.save(str(HERE / "tokenizer.json"))

graph = helper.make_graph(
    [helper.make_node("Gather", ["table", "input_ids"], ["last_hidden_state"])],
    "tiny-embedder",
    [
        helper.make_tensor_value_info("input_ids", TensorProto.INT64, [1, "tokens"]),
        helper.make_tensor_value_info("attention_mask", TensorProto.INT64, [1, "tokens"]),
    ],
    [helper.make_tensor_value_info(
        "last_hidden_state", TensorProto.FLOAT, [1, "tokens", DIMENSIONS])],
    [numpy_helper.from_array(np.stack(table), "table")],
)
model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
model.ir_version = 8
onnx.checker.check_model(model)
onnx.save(model, str(HERE / "model.onnx"))

(HERE / "model.json").write_text(json.dumps({
    "name": "tests/tiny-embedder",
    "revision": "0000000000000000000000000000000000000000",
    "dimensions": DIMENSIONS,
    "pooling": "mean",
    "query_prefix": "query: ",
    "passage_prefix": "passage: ",
}, indent=2) + "\n")
print("written to", HERE)
