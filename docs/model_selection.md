# Model selection

How the models and the runtime were chosen, and what was measured on the target machine. The
method is the two stages in `PROJECT_SCOPE.md` §3: a shortlist from public benchmarks and hard
constraints, then a bake-off on the project's own dev set.

Target machine: MacBook, Apple M4 Pro, 48 GB unified memory (~36–38 GB usable by the GPU at the
default limit), ~273 GB/s memory bandwidth. Decode speed is limited by memory bandwidth, so
mixture-of-experts (MoE) models with few active parameters are preferred.

## 1. Agent model

### Shortlist (stage 1)

| candidate | type | why it's on the list |
|---|---|---|
| Qwen3.6-35B-A3B | MoE, 35B total / 3B active | strong on agent and tool-use benchmarks; fits with room for the KV cache |
| Gemma 4 26B-A4B | MoE, 26B total / 4B active | second family, similar size and speed class |

- **Dropped:** dense ~27B models. They have to read every weight per token, so decoding is several times slower than a 3B-active MoE on this machine.
- **Replaced:** the first shortlist had Qwen3.5-35B-A3B. It was replaced by Qwen3.6-35B-A3B, which has the same size and architecture, is newer, and the vendor claims it is better at agent tasks. No independent τ²-bench number for 3.6 had been published when we made the swap, so the claim is checked by our own dev runs.

### Bake-off on dev (stage 2)

**Status:** only Qwen3.6-35B-A3B has been run so far (rung 0, below). The Gemma 4 run is still open.

## 2. Runtime: mlx-lm

**Decision:** we use the `mlx_lm.server` (mlx-lm 0.32.2), which offers an OpenAI-compatible API on `localhost:8080`.

**Why:** it is the same runtime from rung 0 all the way to the LoRA fine-tuned model, because mlx-lm also trains the adapters. That means a base-model vs fine-tuned comparison can't be thrown off by a runtime difference.

**Not measured:** the planned ~1 h comparison with Ollama (tool-call validity, prefill/decode speed, peak memory) was skipped. We have no evidence that mlx-lm is faster than Ollama on this machine. That is a limitation, not a finding.

**Go/no-go check instead (passed):**
- The model loads and serves with mlx-lm 0.32.2.
- Native tool calls are parsed correctly with thinking both on and off. A test request returned a well-formed `verify_identity` call, so the known issue (mlx-lm #1293, Qwen3.5/3.6 tool calls not parsed) does not affect this version.
- Fallback if tool calls break later: the agent loop would parse `<tool_call>` blocks from the raw text.

**Weights:** `mlx-community/Qwen3.6-35B-A3B-4bit`, 19.8 GB on disk. This is a 4-bit conversion made with mlx-vlm, so it is not the vendor's own quantization. Scores may differ a little from the full-precision model, and published benchmark numbers are for the full model.

## 3. Sampling

pass^k needs temperature > 0, so we use the sampling the model card recommends and never tune it on dev:

| mode | temperature | top_p | top_k | min_p | presence_penalty | repetition_penalty | max output |
|---|---|---|---|---|---|---|---|
| thinking (default) | 1.0 | 0.95 | 20 | 0 | 1.5 | 1.0 | 32,768 |
| non-thinking | 0.7 | 0.8 | 20 | 0 | 1.5 | 1.0 | 4,096 (ours) |

Thinking is turned off with `chat_template_kwargs: {enable_thinking: false}`.

The configs are `configs/models/qwen3.6-35b-a3b-think.yaml` and `configs/models/qwen3.6-35b-a3b.yaml`.

Sampled runs can't be reproduced exactly (see §6).

## 4. Thinking on vs off (rung 0, dev)

Same prompt (`prompts/rung0.md`), 30 dev tasks × 3 trials, same commit (a4da23a).

| | thinking OFF | thinking ON |
|---|---|---|
| success rate | 0.356 [0.22, 0.50] | 0.589 [0.43, 0.74] |
| pass^3 | 0.167 [0.03, 0.30] | 0.467 [0.30, 0.63] |
| card valid | 0.833 | 0.956 |
| completion tokens / trial | 483 | 2,931 |
| latency p50 / p95 | 7.9 s / 14.6 s | 42.2 s / 68.7 s |
| wall clock (90 trials) | 12 min | 68 min |

- **Paired difference (ON − OFF):** success +0.233 [0.13, 0.34], pass^3 +0.300 [0.13, 0.47]. Both intervals exclude 0.
- **Decision:** thinking ON is the standard setting. It costs about 6× the output tokens and about 5× the time per trial, and it buys a large, clearly measurable gain.
- **For the cost chart:** the thinking-off result is kept. The best setup may get one thinking-off run at the end so we can show the speed/quality trade-off.

## 5. Speed and memory on the target machine

- **Peak memory:** phys_footprint is 23 GB for the server with the model loaded and serving the ~7k-token rung-0 prompt (21 GB steady).
- **Prefill:** about 850 tokens/s cold. The first request with the ~7.6k-token prompt takes ~9 s before the first token.
- **Prefix cache:** after the first request, the server reuses the cached shared prefix (system prompt + policy + fee sheet), so the median time to first token falls to 0.05–0.07 s.
- **Decode:** about 70 tokens/s. Each token reads only the ~3B active parameters.

**Why a smaller model would not be much faster:** a MoE with 3B active parameters already decodes like a small dense model. Most of a thinking-ON trial's 40–50 s is spent generating ~3k tokens, not on the model's size.

## 6. Run-to-run noise

The official rung-0 baseline (commit cfea105, thinking ON) was run again after a policy fix that touched only 3 tasks:

| | baseline run (12-22) | earlier thinking-ON run (12-21) | difference [95% CI] |
|---|---|---|---|
| success rate | 0.533 [0.40, 0.67] | 0.589 | −0.056 [−0.18, +0.07] |
| pass^3 | 0.300 [0.13, 0.47] | 0.467 | −0.167 [−0.37, 0.00] |

- **The difference is noise:** both intervals include 0. For example, the flight-change family went from 12/12 to 8/12, and none of its tasks had changed.
- **What follows:** with 30 tasks × 3 trials at temperature 1.0, only differences of roughly ≥ 0.15 in success rate can be told apart from sampling noise. A smaller real improvement will not show up as significant, so we report it as "not detected", not as "no effect".

## 7. Open

- Gemma 4 26B-A4B dev run (agent bake-off).
- Embedding models and rerankers: shortlist in the decisions log; recall@k / MRR bake-off at the RAG step.
- Fine-tuning student (Qwen3.5-4B vs 9B, or Qwen3.6 small models if they exist): selection rule fixed before the dev results.
- Paid ceiling model: chosen after tokens per trial are known (now ~7k in, ~3k out at rung 0).
