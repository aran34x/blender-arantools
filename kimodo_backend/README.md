# Prompt to Animation: Kimodo setup

The **Prompt to Animation (Kimodo)** tool (N-panel > Aran Tools > Animation)
turns a text prompt into an action on an Auto-Rig Pro rig. The motion comes
from [NVIDIA Kimodo](https://github.com/nv-tlabs/kimodo), which needs
PyTorch and an NVIDIA GPU, so it runs outside Blender as a small local
server (`kimodo_server.py`, in this folder). Blender only talks to it over
`http://127.0.0.1:9560`.

## One-time setup (Windows)

1. **Hugging Face access.** Kimodo's text encoder uses the gated
   `meta-llama/Meta-Llama-3-8B-Instruct` model.
   - Request access on <https://huggingface.co/meta-llama/Meta-Llama-3-8B-Instruct>
     and wait for the approval mail.
   - Make a *read* token at <https://huggingface.co/settings/tokens>.
2. **Python environment** (Miniconda is the easiest):
   ```bat
   conda create -n kimodo python=3.10 -y
   conda activate kimodo
   pip install torch --index-url https://download.pytorch.org/whl/cu124
   pip install git+https://github.com/nv-tlabs/kimodo.git
   pip install --upgrade huggingface_hub
   hf auth login
   ```
   Pick the PyTorch CUDA build that matches your driver at
   <https://pytorch.org/get-started/locally/>. Check the GPU is seen:
   `python -c "import torch; print(torch.cuda.is_available())"` must print `True`.
3. **Find the environment's python.exe**:
   `python -c "import sys; print(sys.executable)"` (inside the activated
   env), e.g. `C:\Users\you\miniconda3\envs\kimodo\python.exe`.
4. In Blender, open the tool and paste that path into **Python** (it's
   also in Edit > Preferences > Add-ons > Aran Tools).
5. Graphics card with **less than ~17 GB of VRAM**: tick **Encoder on CPU**
   (runs the Llama text encoder on the CPU, GPU use drops under 3 GB).

The first **Start Server** downloads the Kimodo model and the text encoder
(several GB) into the Hugging Face cache, so the first start takes a while.
Its console window shows the progress. After that, a start takes about a
minute and every prompt a few seconds to tens of seconds.

## Use

1. **Start Server** and wait for *Server: ready* (refresh button to re-check).
2. Pick the Auto-Rig Pro armature in **Rig** (or make it active).
3. Type a prompt, e.g. `A person jogs forward, stops and looks around.`
   Several sentences play one after another. **Seconds** is one length for
   all sentences or one per sentence (`3 4 2`).
4. **Generate Motion**. Esc cancels. The result is a new action on the rig,
   `KM_<prompt words>` (fake user, so it's kept). With **Variations** > 1
   every take is its own action (`..._01`, `..._02`) and the first is put on
   the rig. The rig's previous action is kept (fake user too).

**Retarget a Kimodo BVH...** does the same for a BVH you made yourself with
`kimodo_gen "prompt" --bvh --bvh_standard_tpose` or exported from Kimodo's
web demo (`kimodo_demo`), which is the place for keyframe, path and
end-effector constraints.

You can also run the server by hand instead of **Start Server**:
```bat
conda activate kimodo
python "<add-on folder>\kimodo_backend\kimodo_server.py" --port 9560
```

## What the retarget does

- The BVH is Kimodo's SOMA 77-joint skeleton (T-pose rest). It is turned to
  face like the rig, scaled by the leg-length ratio and its hips put on
  `c_root_master.x`.
- Every mapped ARP control copies its SOMA bone's world rotation change.
  Arms, legs, hands, fingers and feet are first swung so they point where
  the SOMA bone points in T-pose, so A-pose rigs work too.
- `c_root_master.x` also gets the hips' location (**In Place** keeps it on
  the spot).
- Baked per frame onto the FK controls (`c_arm_fk`, `c_forearm_fk`,
  `c_hand_fk`, fingers, `c_thigh_fk`, `c_leg_fk`, `c_foot_fk`, `c_toes_fk`),
  spine (`c_spine_01..03`), neck (`c_subneck_1`/`c_neck`) and `c_head`.
  `ik_fk_switch` is keyed to FK on the hands and feet.

Limits for now: no IK feet, so a rig with very different proportions can
slide or dip its feet a little; `c_traj` root motion is not extracted; the
jaw and eyes are not mapped.

## Licenses (check before shipping a game)

- Kimodo code: Apache-2.0.
- **Kimodo-SOMA** models (the ones this tool uses): NVIDIA Open Model
  License. Commercial use is allowed and NVIDIA claims no ownership of the
  generated motions. Redistributing the model itself needs the license and
  a "Licensed by NVIDIA Corporation under the NVIDIA Open Model License"
  notice; using it only to make animations doesn't redistribute it.
  Bypassing its safety guardrails ends the license.
- **Kimodo-SMPLX** is under NVIDIA's internal R&D license: not for
  commercial use. This tool doesn't use it (SOMA only).
- The Llama-3 text encoder is under the Meta Llama 3 Community License
  (commercial use allowed below 700 M monthly users).
