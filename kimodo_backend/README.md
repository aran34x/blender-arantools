# Prompt to Animation: Kimodo setup

The **Prompt to Animation (Kimodo)** tool (N-panel > Aran Tools > Animation)
turns a text prompt into an action on an Auto-Rig Pro rig. The motion comes
from [NVIDIA Kimodo](https://github.com/nv-tlabs/kimodo), which needs
PyTorch and an NVIDIA GPU, so it runs outside Blender as a small local
server (`kimodo_server.py`, in this folder). Blender only talks to it over
`http://127.0.0.1:9560`.

## Setup: press Install Kimodo

Open the tool. Until Kimodo is installed it shows a drive list (with the
free space of each) and one **Install Kimodo** button with a progress bar.
Pick the drive; the installer makes its own `AranTools\Kimodo` folder at
its root and puts everything there. Then it:

1. checks the NVIDIA card (name, memory, driver) with `nvidia-smi`;
2. checks there's ~30 GB free;
3. downloads [uv](https://github.com/astral-sh/uv) and makes a private
   Python 3.10 with it;
4. installs PyTorch built for the driver's CUDA version (tries cu130,
   cu128, cu126, cu118 from newest down until the GPU is usable);
5. installs Kimodo from its GitHub archive (no git needed);
6. checks the Hugging Face token and Llama 3 access;
7. downloads the Kimodo model and the Llama 3 text encoder (~17 GB, the
   bar follows the download);
8. checks everything imports and the GPU is visible.

Everything goes into `<drive>:\AranTools\Kimodo`: `uv`, `python`, `env`
(Python + PyTorch + Kimodo), `huggingface` (the models and the token),
the logs. Nothing is installed system-wide, and deleting that folder
removes it all. The chosen drive is remembered in
`%APPDATA%\AranTools\kimodo_location.json`. Steps already done are skipped, so
pressing the button again resumes after a stop or repairs a broken step.
The install log is in that folder (Open Install Log button).

The text encoder is put on the processor automatically when the card has
less than 17 GB of memory (Text Encoder: Auto; can be forced in More).

### The one manual part: Hugging Face

Kimodo reads prompts with Meta's Llama 3. It's free, but Meta wants each
user to accept its license with their own account, so a program can't do
it for you. The panel has a button for each step:

1. Make a free Hugging Face account (or log in).
2. Open the Llama 3 page, fill in the short form and press Agree. Meta
   approves it by email, usually within minutes to a few hours.
3. Create a token (type Read) and copy it.
4. Paste it in the panel and press Install again.

The token is saved in `<drive>:\AranTools\Kimodo\huggingface\token`,
never in the .blend file.
Steps 1 to 5 above run while you wait for the approval.

## Use

1. Pick the Auto-Rig Pro armature in **Rig** (or make it active).
2. Type a prompt, e.g. `A person jogs forward, stops and looks around.`
   Several sentences play one after another.
3. The length comes from the scene's frame range, shared evenly by the
   lines.
4. **Generate Motion**. If Kimodo isn't running it starts by itself in the
   background (5-10 minutes the first time). Esc cancels.

Where the motion goes: a hidden action (`.KM_<your action>`, the dot keeps
it out of Blender's action lists) on an NLA track called **Kimodo**, under
your own action. Your action, its keys and its IK/FK switches are never
changed. **Show** (above the takes): **AI Take** = only the take (your
action is muted, still there); **My Keys** = your keys, the take plays only
where you have none; **Take + My Keys** = your keys added on top as tweaks.
Clicking a take switches to AI Take. Switching to another action shows
that action's own take, if any.
Note: the motion is on the FK controls; a limb you key to IK follows your
IK controls instead.

**Takes**: every generated motion (each Variation too) is kept in the
panel's Takes list (files in `<drive>:\AranTools\Kimodo\takes`); click
one to put it on the rig, X forgets it.

**Use My Keys**: Kimodo hits the poses you keyed, on the frames you keyed
them, and fills in the motion between them (with the prompt saying what
happens). It reads the pose the rig really shows on each keyed frame, IK
limbs included. The Kimodo model has no finger joints, so your finger keys
are copied onto the take as they are. `soma_tpose.bvh` (from Kimodo,
Apache-2.0) is the SOMA skeleton used to read the poses.

**Arm Spread / Leg Spread** (saved per rig): turn the arms / legs outward
for wide characters whose limbs go into the body; the feet stay flat. The
values update the motion live (a moment after you let go), no new
generation needed.

Kimodo stays loaded, also across Blender restarts (More > Keep Kimodo
Loaded), until you press its pause button or it has been idle for a few
hours.

**More > Retarget a Kimodo BVH...** does the same for a BVH you made with
`kimodo_gen "prompt" --bvh --bvh_standard_tpose` or exported from Kimodo's
web demo (`kimodo_demo`), which is the place for keyframe, path and
end-effector constraints.

### Kimodo installed by hand instead

Put that environment's python.exe in **More > Python** (also in the add-on
preferences). Or run the server yourself:
```bat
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
