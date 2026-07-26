#!/usr/bin/env bash
# Lean + Mathlib + REPL setup for the ProofBridge verification harness, pinned to Lean v4.15.0.
# Designed for Hyak (or any Linux). Everything installs under a SCRATCH dir to avoid HOME quota.
# CPU-only -- no GPU needed.
#
# Usage (on a Hyak compute/build node, NOT the login node for the build step):
#   export LEANHARNESS_SCRATCH=/gscratch/<your-group>/$USER/leanharness   # <-- EDIT
#   bash setup_lean.sh
#
# Time: ~20-40 min (Mathlib prebuilt-cache download + REPL build). Disk: a few GB.
set -euo pipefail

: "${LEANHARNESS_SCRATCH:?Set LEANHARNESS_SCRATCH to a scratch path with several GB free}"
LEAN_VERSION="${LEAN_VERSION:-4.15.0}"
# Pins taken from ProofBridge/LEAN_interaction/checkLEAN.py (known-compatible with Lean v4.15.0):
REPL_REV="${REPL_REV:-21966799da3691a0912b5a15193585bd2dd7165d}"
MATHLIB_REV="${MATHLIB_REV:-v4.15.0}"
PROJ="$LEANHARNESS_SCRATCH/leanproj"        # keep this basename: the lakefile lib is «Leanproj»

export ELAN_HOME="$LEANHARNESS_SCRATCH/elan"
export PATH="$ELAN_HOME/bin:$PATH"
mkdir -p "$LEANHARNESS_SCRATCH"

# 1. elan + Lean toolchain, installed scratch-local
if ! command -v elan >/dev/null 2>&1; then
  echo "==> installing elan into $ELAN_HOME"
  curl https://elan.lean-lang.org/elan-init.sh -sSf | sh -s -- -y --no-modify-path \
    --default-toolchain "leanprover/lean4:$LEAN_VERSION"
fi
elan toolchain install "leanprover/lean4:$LEAN_VERSION"
elan default "leanprover/lean4:$LEAN_VERSION"
lean --version

# 2. create the lake project once
if [ ! -d "$PROJ" ]; then
  echo "==> creating lake project at $PROJ"
  mkdir -p "$(dirname "$PROJ")"
  ( cd "$(dirname "$PROJ")" && lake new "$(basename "$PROJ")" )
fi
rm -f "$PROJ/lakefile.toml"                  # avoid lakefile.toml/.lean conflict on newer lake

# 3. pinned lakefile (mathlib + REPL), mirroring checkLEAN.py
cat > "$PROJ/lakefile.lean" <<EOF
import Lake
open Lake DSL

require mathlib from git
  "https://github.com/leanprover-community/mathlib4" @ "$MATHLIB_REV"

require REPL from git
  "https://github.com/leanprover-community/repl.git" @ "$REPL_REV"

package «leanproj» where

@[default_target]
lean_lib «Leanproj» where
EOF
echo "leanprover/lean4:$LEAN_VERSION" > "$PROJ/lean-toolchain"

# 4. fetch deps + prebuilt Mathlib cache (avoids compiling Mathlib) + build REPL exe
cd "$PROJ"
lake update
lake exe cache get
lake build

# 5. verify the toolchain is exactly what we pinned
TC="$(cat "$PROJ/lean-toolchain")"
[ "$TC" = "leanprover/lean4:$LEAN_VERSION" ] || { echo "X unexpected toolchain: $TC"; exit 1; }

echo
echo "==> setup complete."
echo "    Add to your env (and your sbatch scripts):"
echo "      export ELAN_HOME=$ELAN_HOME"
echo "      export PATH=\$ELAN_HOME/bin:\$PATH"
echo "      export LEANHARNESS_PROJECT_DIR=$PROJ"
echo "    Then validate:  python smoke_test.py"
