# Release 0.5.1

This patch prepares the installer to upgrade an existing Senko installation with the
features introduced in 0.5.0. The runtime, its memory and Telegram behavior remain as
specified in the [0.5.0 feature notes](release-0.5.0.md).

## Upgrade

Use the release checkout and your regular desktop login. Preview the intended upgrade:

```sh
python3 -m deployment.install --desktop-user YOUR_LOGIN
```

Apply from an interactive terminal so credentials can be entered privately:

```sh
sudo python3 -m deployment.install --desktop-user YOUR_LOGIN --apply
```

The preview does not install dependencies, download models, change services, or ask for
credentials. Applying the upgrade requires root and stops the running services while
updating the installed checkout. Follow the [installation and upgrade guide](../deployment/INSTALL.md)
for prerequisites, configuration, preservation rules and recovery.

## Installer changes

- Synchronize the locked workspace with the `memory` extra so local embeddings are
  available in Core's environment.
- Prepare or reuse the local embedding model and the selected Whisper model as the
  unprivileged `Senka` account before services start. An online apply can download
  missing default models; custom valid local model directories are preserved.
- Carry the supported speech, memory and scheduling settings from checkout/legacy
  configuration while giving `/etc/senka/core.env` precedence. Persist consistent
  defaults, including CPU/int8 when CPU recognition was selected without a dtype.
- Update bundled skill files in an existing real skills directory, back up replaced
  bundled files, and preserve unrelated custom additions. Existing memory, task data,
  Telegram authorization and model data remain outside the application payload.
- Install the documentation along with the application so upgrade instructions remain
  available under the installed checkout.

For an offline upgrade, dependencies and models must already be locally available:

```sh
sudo python3 -m deployment.install --desktop-user YOUR_LOGIN --apply --offline
```

Offline mode prohibits dependency/model downloads. A missing dependency or model causes
an actionable failure before services are started. Retry online or prepare the required
cache/model assets first. Invalid nonempty custom model directories are preserved and
must be repaired explicitly rather than overwritten.

## Validation and limits

All four workspace packages and the lock metadata are version 0.5.1. This release keeps
the locked dependency versions from 0.5.0; it does not perform unrelated package upgrades.

Validation uses temporary installation trees, fake account/service operations and model
fixtures. It must not be interpreted as a completed root installation on the owner's
machine, a downloaded-model quality benchmark, or an exercised live Telegram/API session.
Models and the new optional dependency stack are not installed into the development
environment by preparing this release.

The [0.5.0 resource limits and VPS estimates](resources-and-vps.md) still apply. In
particular, this installer patch does not achieve the desired total Sleep RSS below
100 MB or add a remote phone/browser transport.
