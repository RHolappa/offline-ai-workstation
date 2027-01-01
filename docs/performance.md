# Performance and llama.cpp upgrades

Every step here is optional. Start only after a successful local chat, in this order. Each script runs on Ubuntu from `gateway/`, needs `sudo`, and restarts `llama-qwen4`, so requests in progress drop.

| Step | Script | Effect | Undo |
| --- | --- | --- | --- |
| 1 | `qwen_context.sh` | Context from 8,192 tokens to 2 × 32,768 | `--restore` |
| 2 | `qwen_batch.sh` | Prompt-processing batch from 512 to 2,048 | `--restore` |
| 3 | `llama_upgrade.py` | Newer llama.cpp, optional MoE cache | `revert` |

Steps 1 and 2 go back by themselves if Qwen does not start, the context is wrong, or too little VRAM is left.

## Measure

```sh
sudo python3 -I qwen_bench.py
sudo bash qwen_tune.sh
```

`qwen_bench.py` measures the running server and needs step 1 first. `qwen_tune.sh` tries six combinations of `--n-cpu-moe` and `-ub` on port 8091 and does not change the permanent setting. Qwen is away for about 6 minutes.

## Upgrade llama.cpp

The kit installs b13274. `llama_upgrade.py` compiles b13725 beside it, measures both with the same work, and switches only when the measurement meets the limits in the script.

```sh
sudo python3 -I llama_upgrade.py build     # about 4 min, Qwen keeps running
sudo python3 -I llama_upgrade.py measure   # Qwen away about 3 min, ends with a recommendation
sudo python3 -I llama_upgrade.py switch    # or: switch --moe, if the measurement recommends it
sudo python3 -I llama_upgrade.py revert    # back to the previous version and setting
```

- **Network.** Only `build` needs one. It fetches a single pinned commit from GitHub, and Git checks the content against that commit id. Fetched code runs as the restricted `ai` account. The finished build is then owned by root.
- **Safety.** An error during the switch restores the old version. The old build stays on disk as `/srv/ai/llama-b13274`. During a measurement the script stops if memory runs short or the GPU reaches 85 °C.
- **Settings.** A changed Qwen setting makes the measurement invalid. Measure again after steps 1 or 2.

`switch --moe` keeps the model's experts (20.4 GiB) locked in RAM and the most used ones on the GPU. The size is chosen during the measurement and saved as a fixed value, so every start gives the same result. It needs 64 GB of RAM.

## Reference results

Measured on the [reference hardware](hardware.md) in December 2026, in tokens per second. Your numbers will differ.

| Batch size (`-ub`) | Prompt processing |
| --- | ---: |
| 512 | 801 |
| 2048 | 1842 |

| Version | Prompt | Code | Prose | Two at once | After a long prompt | Free RAM |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| b13274 | 1889 | 55.7 | 56.4 | 73.9 | 51.9 | 47.0 GB |
| b13725 | 1952 | 56.7 | 56.7 | 76.5 | 54.8 | 47.1 GB |
| b13725 with MoE cache | 2088 | 75.9 | 78.5 | 111.9 | 69.5 | 26.2 GB |

These come from the reference workstation, which has run b13725 with the MoE cache since 31 December 2026. It uses an earlier form of these scripts, with Finnish prompts. The versions in this repository add the llama-server API key and have been covered by unit tests only.
