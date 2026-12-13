#!/usr/bin/env python3
"""Build a UniGaze ONNX graph straight from the official safetensors checkpoint.

UniGaze (Qin, Zhang, Sugano; WACV 2026) ships PyTorch weights on Hugging Face under the
ModelGo MG-NC-RAI-2.0 non-commercial license. panemog never redistributes them: the user's
machine downloads the checkpoint from Hugging Face and this module rebuilds the plain timm
ViT forward pass as an ONNX graph locally, so the runtime needs neither torch nor timm.

Architecture (timm 0.3.2 VisionTransformer, global_pool=False, as in ``unigaze.models.mae``):
patch conv -> [cls | patches] + pos_embed -> N x (pre-LN MHSA + pre-LN GELU MLP) -> LN ->
cls token -> ``gaze_fc`` (pitch, yaw in radians, normalized-camera frame).

The graph has two outputs: ``gaze`` [1, 2] and ``feat`` [1, D] (the final cls embedding,
used for per-user calibration).
"""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from typing import Any

import numpy as np

OPSET = 17
INPUT_SIZE = 224


def _read_safetensors(path: Path) -> dict[str, np.ndarray]:
    """Minimal safetensors reader (F32/F16/BF16) that avoids the safetensors dependency."""
    dtypes = {"F32": np.float32, "F16": np.float16}
    out: dict[str, np.ndarray] = {}
    with path.open("rb") as fh:
        (hlen,) = struct.unpack("<Q", fh.read(8))
        header = json.loads(fh.read(hlen))
        base = 8 + hlen
        for name, meta in header.items():
            if name == "__metadata__":
                continue
            start, end = meta["data_offsets"]
            fh.seek(base + start)
            raw = fh.read(end - start)
            dt = meta["dtype"]
            if dt == "BF16":
                arr = (np.frombuffer(raw, dtype=np.uint16).astype(np.uint32) << 16).view(np.float32)
            elif dt in dtypes:
                arr = np.frombuffer(raw, dtype=dtypes[dt]).astype(np.float32)
            else:
                raise ValueError(f"unsupported dtype {dt} for {name}")
            out[name] = arr.reshape(meta["shape"]).copy()
    return out


def infer_config(sd: dict[str, np.ndarray]) -> dict[str, int]:
    """Derive patch size, width, depth, and heads from tensor shapes."""
    pw = sd["vit.patch_embed.proj.weight"]
    dim = int(pw.shape[0])
    patch = int(pw.shape[2])
    depth = 0
    while f"vit.blocks.{depth}.attn.qkv.weight" in sd:
        depth += 1
    # timm ViT-B/L/H head dims are all 64 (B: 12x64, L: 16x64, H: 16x80)
    heads = {768: 12, 1024: 16, 1280: 16}.get(dim)
    if heads is None:
        raise ValueError(f"unknown ViT width {dim}")
    tokens = int(sd["vit.pos_embed"].shape[1])
    grid = int(round(math.sqrt(tokens - 1)))
    if grid * patch != INPUT_SIZE:
        raise ValueError(f"pos_embed grid {grid} x patch {patch} != {INPUT_SIZE}")
    return {"dim": dim, "patch": patch, "depth": depth, "heads": heads, "tokens": tokens}


def build_model(sd: dict[str, np.ndarray]) -> Any:
    from onnx import TensorProto, helper, numpy_helper

    cfg = infer_config(sd)
    dim, patch, depth, heads, tokens = cfg["dim"], cfg["patch"], cfg["depth"], cfg["heads"], cfg["tokens"]
    hd = dim // heads
    nodes: list[Any] = []
    inits: list[Any] = []
    counter = [0]

    def init(name: str, arr: np.ndarray) -> str:
        inits.append(numpy_helper.from_array(np.array(arr, copy=True, order="C"), name))
        return name

    def const_i64(vals: list[int]) -> str:
        counter[0] += 1
        return init(f"c_i64_{counter[0]}", np.array(vals, dtype=np.int64))

    def const_f(val: float) -> str:
        counter[0] += 1
        return init(f"c_f_{counter[0]}", np.array(val, dtype=np.float32))

    def node(op: str, ins: list[str], **attrs: Any) -> str:
        counter[0] += 1
        out = f"{op.lower()}_{counter[0]}"
        nodes.append(helper.make_node(op, ins, [out], **attrs))
        return out

    def linear(x: str, prefix: str) -> str:
        w = init(f"{prefix}.weight_t", sd[f"{prefix}.weight"].T.astype(np.float32))
        b = init(f"{prefix}.bias", sd[f"{prefix}.bias"].astype(np.float32))
        return node("Add", [node("MatMul", [x, w]), b])

    def layer_norm(x: str, prefix: str) -> str:
        w = init(f"{prefix}.weight", sd[f"{prefix}.weight"].astype(np.float32))
        b = init(f"{prefix}.bias", sd[f"{prefix}.bias"].astype(np.float32))
        return node("LayerNormalization", [x, w, b], axis=-1, epsilon=1e-6)

    # Patch embedding
    pw = init("vit.patch_embed.proj.weight", sd["vit.patch_embed.proj.weight"])
    pb = init("vit.patch_embed.proj.bias", sd["vit.patch_embed.proj.bias"])
    x = node("Conv", ["face", pw, pb], kernel_shape=[patch, patch], strides=[patch, patch], pads=[0, 0, 0, 0])
    x = node("Reshape", [x, const_i64([1, dim, tokens - 1])])
    x = node("Transpose", [x], perm=[0, 2, 1])
    cls = init("vit.cls_token", sd["vit.cls_token"])
    x = node("Concat", [cls, x], axis=1)
    x = node("Add", [x, init("vit.pos_embed", sd["vit.pos_embed"])])

    scale = const_f(hd ** -0.5)
    inv_sqrt2 = const_f(1.0 / math.sqrt(2.0))
    half = const_f(0.5)
    one = const_f(1.0)
    qkv_shape = const_i64([1, tokens, 3, heads, hd])
    merge_shape = const_i64([1, tokens, dim])
    idx = [init(f"c_idx_{i}", np.array(i, dtype=np.int64)) for i in range(3)]

    for i in range(depth):
        p = f"vit.blocks.{i}"
        h = layer_norm(x, f"{p}.norm1")
        qkv = linear(h, f"{p}.attn.qkv")
        qkv = node("Reshape", [qkv, qkv_shape])
        qkv = node("Transpose", [qkv], perm=[2, 0, 3, 1, 4])  # [3, 1, H, T, hd]
        q = node("Gather", [qkv, idx[0]], axis=0)
        k = node("Gather", [qkv, idx[1]], axis=0)
        v = node("Gather", [qkv, idx[2]], axis=0)
        attn = node("MatMul", [node("Mul", [q, scale]), node("Transpose", [k], perm=[0, 1, 3, 2])])
        attn = node("Softmax", [attn], axis=-1)
        o = node("MatMul", [attn, v])  # [1, H, T, hd]
        o = node("Reshape", [node("Transpose", [o], perm=[0, 2, 1, 3]), merge_shape])
        x = node("Add", [x, linear(o, f"{p}.attn.proj")])

        h = layer_norm(x, f"{p}.norm2")
        h = linear(h, f"{p}.mlp.fc1")
        gelu = node("Mul", [node("Mul", [h, half]), node("Add", [node("Erf", [node("Mul", [h, inv_sqrt2])]), one])])
        x = node("Add", [x, linear(gelu, f"{p}.mlp.fc2")])

    x = layer_norm(x, "vit.norm")
    feat = node("Gather", [x, idx[0]], axis=1)  # cls token -> [1, D]
    nodes.append(helper.make_node("Identity", [feat], ["feat"]))
    gaze = linear(feat, "gaze_fc")
    nodes.append(helper.make_node("Identity", [gaze], ["gaze"]))

    graph = helper.make_graph(
        nodes,
        "unigaze",
        [helper.make_tensor_value_info("face", TensorProto.FLOAT, [1, 3, INPUT_SIZE, INPUT_SIZE])],
        [
            helper.make_tensor_value_info("gaze", TensorProto.FLOAT, [1, 2]),
            helper.make_tensor_value_info("feat", TensorProto.FLOAT, [1, dim]),
        ],
        inits,
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", OPSET)], producer_name="panemog")
    model.ir_version = 8
    return model, cfg


def convert(safetensors_path: Path | str, onnx_path: Path | str) -> dict[str, int]:
    """Convert a UniGaze safetensors checkpoint into ``onnx_path`` (+ ``.data`` sidecar)."""
    import onnx

    src = Path(safetensors_path)
    dst = Path(onnx_path)
    sd = _read_safetensors(src)
    model, cfg = build_model(sd)
    del sd
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    data_name = dst.name + ".data"
    tmp_data = dst.parent / (tmp.name + ".data")
    onnx.save_model(
        model,
        str(tmp),
        save_as_external_data=True,
        all_tensors_to_one_file=True,
        location=tmp.name + ".data",
        size_threshold=1024,
    )
    # Re-point external data to the final sidecar name, then move both atomically-ish.
    m = onnx.load_model(str(tmp), load_external_data=False)
    for t in m.graph.initializer:
        for entry in t.external_data:
            if entry.key == "location":
                entry.value = data_name
    tmp_data.replace(dst.parent / data_name)
    onnx.save_model(m, str(tmp))
    tmp.replace(dst)
    return cfg


if __name__ == "__main__":
    import sys

    print(json.dumps(convert(sys.argv[1], sys.argv[2])))
