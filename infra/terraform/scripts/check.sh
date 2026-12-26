#!/usr/bin/env bash
# make infra-check: are the tools installed and is gcloud signed in? Prints how to fix whatever is missing.
set -uo pipefail

ok=1
mac=$([[ "$(uname)" == "Darwin" ]] && echo 1 || echo 0)

have() { command -v "$1" >/dev/null 2>&1; }
# Homebrew's gcloud keeps its components (gke-gcloud-auth-plugin) in its own bin, off PATH.
if have gcloud; then PATH="$PATH:$(dirname "$(readlink -f "$(command -v gcloud)")")"; fi
pass() { printf '  \033[32mok\033[0m    %s\n' "$1"; }
fail() { printf '  \033[31mmissing\033[0m %s\n          -> %s\n' "$1" "$2"; ok=0; }

echo "Tools"
if have terraform; then
  v=$(terraform version -json 2>/dev/null | python3 -c 'import sys,json;print(json.load(sys.stdin)["terraform_version"])' 2>/dev/null)
  if python3 -c "import sys;v=tuple(map(int,'$v'.split('.')[:2]));sys.exit(0 if v>=(1,9) else 1)" 2>/dev/null; then
    pass "terraform $v"
  else
    fail "terraform >= 1.9 (found $v)" "upgrade: $([[ $mac == 1 ]] && echo 'brew upgrade hashicorp/tap/terraform' || echo 'https://developer.hashicorp.com/terraform/install')"
  fi
else
  fail "terraform" "$([[ $mac == 1 ]] && echo 'brew tap hashicorp/tap && brew install hashicorp/tap/terraform' || echo 'https://developer.hashicorp.com/terraform/install')"
fi

if have gcloud; then
  pass "gcloud $(gcloud version --format='value(Google Cloud SDK)' 2>/dev/null)"
else
  fail "gcloud" "$([[ $mac == 1 ]] && echo 'brew install --cask google-cloud-sdk' || echo 'https://cloud.google.com/sdk/docs/install')"
fi

if have kubectl; then pass "kubectl"; else fail "kubectl" "gcloud components install kubectl  (or: brew install kubectl)"; fi

if have gke-gcloud-auth-plugin; then
  pass "gke-gcloud-auth-plugin"
else
  fail "gke-gcloud-auth-plugin (kubectl's GKE sign-in)" "gcloud components install gke-gcloud-auth-plugin"
fi

if have helm; then pass "helm"; else fail "helm (deploys the workloads)" "$([[ $mac == 1 ]] && echo 'brew install helm' || echo 'https://helm.sh/docs/intro/install/')"; fi

echo "Sign-in"
if have gcloud; then
  acct=$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null | head -1)
  if [[ -n "$acct" ]]; then pass "gcloud account signed in"; else fail "gcloud sign-in" "make infra-login"; fi
  if gcloud auth application-default print-access-token >/dev/null 2>&1; then
    pass "application default credentials (Terraform uses these)"
  else
    fail "application default credentials" "make infra-login"
  fi
fi

echo
if [[ $ok == 1 ]]; then echo "Ready. Next: make infra-config ENV=staging"; else echo "Install them all with: make infra-install  (then make infra-check again)"; exit 1; fi
