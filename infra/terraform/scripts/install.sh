#!/usr/bin/env bash
# make infra-install: install whichever deploy tools are missing (terraform, gcloud, kubectl, the GKE auth plugin,
# helm). Already-installed tools are left alone. macOS: Homebrew. Linux: prints the official install pages.
#   DRY_RUN=1 make infra-install   shows what would be installed, installs nothing
set -euo pipefail

have() { command -v "$1" >/dev/null 2>&1; }
run() {
  echo "+ $*"
  if [[ "${DRY_RUN:-0}" != "1" ]]; then "$@"; fi
}

if [[ "$(uname)" != "Darwin" ]]; then
  echo "Automatic install is for macOS (Homebrew). On Linux, install what make infra-check reports missing:"
  have terraform || echo "  terraform: https://developer.hashicorp.com/terraform/install"
  have gcloud    || echo "  gcloud:    https://cloud.google.com/sdk/docs/install"
  have kubectl   || echo "  kubectl:   gcloud components install kubectl  (or your distro's package)"
  have gke-gcloud-auth-plugin || echo "  gke-gcloud-auth-plugin: https://cloud.google.com/kubernetes-engine/docs/how-to/cluster-access-for-kubectl#install_plugin"
  have helm      || echo "  helm:      https://helm.sh/docs/intro/install/"
  exit 0
fi

if ! have brew; then
  echo "Homebrew is needed first: https://brew.sh (then run make infra-install again)"
  exit 1
fi

if have terraform; then echo "ok    terraform"; else run brew tap hashicorp/tap && run brew install hashicorp/tap/terraform; fi
if have gcloud;    then echo "ok    gcloud";    else run brew install --cask google-cloud-sdk; fi
if have kubectl;   then echo "ok    kubectl";   else run brew install kubectl; fi
if have helm;      then echo "ok    helm";      else run brew install helm; fi

# The GKE auth plugin is a gcloud component. A gcloud installed just now may not be on PATH in this shell yet.
gcloud_bin=$(command -v gcloud || echo "$(brew --prefix)/share/google-cloud-sdk/bin/gcloud")
if have gke-gcloud-auth-plugin; then
  echo "ok    gke-gcloud-auth-plugin"
elif [[ -x "$gcloud_bin" || "${DRY_RUN:-0}" == "1" ]]; then
  run "$gcloud_bin" components install gke-gcloud-auth-plugin --quiet
else
  echo "gcloud not found after install: open a new shell, then run make infra-install again"
  exit 1
fi

echo
if ! have gcloud && [[ "${DRY_RUN:-0}" != "1" ]]; then
  echo "gcloud was installed but this shell can't see it yet. Add it to your shell (once):"
  echo "  echo 'source \"\$(brew --prefix)/share/google-cloud-sdk/path.zsh.inc\"' >> ~/.zshrc && exec zsh"
fi
echo "Done. Next: make infra-check, then make infra-login"
