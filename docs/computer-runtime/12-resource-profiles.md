# Basic / Browser / Full 模板资源占用（任务书 §12.2）

> 生成时间：2026-12-04T09:20:35+00:00  
> 镜像：Basic `general-agent-platform/workspace-sandbox:1.0.0`；Computer `gap/computer-sandbox:1.0.1`（sha256:2a52fd028e7b…）  
> 安全档位：CapDrop=ALL + no-new-privileges，非 privileged；Computer 模板 `/dev/shm=2g`。

| 模板 | 场景 | CPU | 内存 (MiB) | PIDs | Xvnc |
|---|---|---|---|---|---|
| Basic | idle | 0.01% | 13.9 | 2 | - |
| Basic | loaded | 97.36% | 145.5 | 6 | - |
| Browser | idle | 0.28% | 370.1 | 75 | no |
| Browser | loaded | 0.24% | 389.6 | 75 | no |
| Full | idle | 3.88% | 595.8 | 188 | yes |
| Full | loaded | 2.06% | 689.9 | 173 | yes |

> Basic 的 loaded 为 8s CPU/内存压力（`bytearray(128MiB)` + busy loop）期间采样；Browser/Full 的 loaded 为导航 example.com 并截图后采样；Browser 档通过 `DISABLE_VNC=true` 启动且实测无 Xvnc 进程。
> 该结果只用于模板相对成本对照，不作为容量承诺；Full 模板的 2h 连续资源曲线见
> `09-performance-matrix.md` 与 `perf-2h-resources.jsonl`（同一 1.0.1 镜像）。

