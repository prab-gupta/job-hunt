#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

echo "=== AI Job Search Framework Setup ==="

# 1. Check prerequisites
echo "Checking prerequisites..."
command -v python3 >/dev/null 2>&1 || { echo >&2 "Error: python3 is required. Aborting."; exit 1; }

HAS_BUN=false
HAS_NPM=false
if command -v bun >/dev/null 2>&1; then
    HAS_BUN=true
    echo "  [x] bun detected ($(bun --version))"
elif command -v npm >/dev/null 2>&1; then
    HAS_NPM=true
    echo "  [x] npm detected ($(npm --version))"
else
    echo "  [!] Neither bun nor npm detected. Portal search CLIs may require node/bun."
fi

if command -v tectonic >/dev/null 2>&1; then
    echo "  [x] tectonic detected"
else
    echo "  [!] Warning: tectonic not found. Install via: brew install tectonic"
fi

if command -v xelatex >/dev/null 2>&1; then
    echo "  [x] xelatex detected"
else
    echo "  [!] Warning: xelatex not found (cover letters need it). Install TeX Live / MacTeX (brew install --cask mactex-no-gui)"
fi

if command -v pdfinfo >/dev/null 2>&1; then
    echo "  [x] pdfinfo detected"
else
    echo "  [!] Warning: pdfinfo not found. Install via: brew install poppler"
fi

# 2. Initialize environment config
if [ ! -f .env ]; then
    echo "Initializing .env from config/.env.example..."
    cp config/.env.example .env
fi

# 3. Initialize candidate profile if missing
if [ ! -f config/profile.json ]; then
    echo "Initializing config/profile.json from config/profile.example.json..."
    cp config/profile.example.json config/profile.json
    echo "  -> Please update config/profile.json with your actual candidate details."
fi

# 4. Initialize the three tracker CSV copies (must stay byte-identical) from the template
for csv in applications.csv data/csvs/applications.csv loop/applications.csv; do
    if [ ! -f "$csv" ]; then
        echo "Initializing $csv from templates/applications_template.csv..."
        mkdir -p "$(dirname "$csv")"
        cp templates/applications_template.csv "$csv"
    fi
done

# 5. Build search skills (portal CLIs are optional; a failed install where a package manager exists is an error)
echo "Installing search CLI dependencies..."
FAILED_INSTALLS=()
if [ "$HAS_BUN" = true ] || [ "$HAS_NPM" = true ]; then
    for skill_dir in .agents/skills/*-search/cli; do
        [ -d "$skill_dir" ] || continue
        echo "  Configuring $(basename "$(dirname "$skill_dir")")..."
        if [ "$HAS_BUN" = true ]; then
            install_cmd=(bun install --silent)
        else
            install_cmd=(npm install --silent)
        fi
        if ! log=$(cd "$skill_dir" && "${install_cmd[@]}" 2>&1); then
            echo "$log" | tail -n 5 | sed 's/^/      /'
            FAILED_INSTALLS+=("$skill_dir")
        fi
    done
else
    echo "  [!] Warning: no bun/npm, skipped portal CLI installs (optional; install bun and re-run)."
fi

if [ "${#FAILED_INSTALLS[@]}" -gt 0 ]; then
    echo ""
    echo "ERROR: dependency install failed for:" >&2
    printf '  - %s\n' "${FAILED_INSTALLS[@]}" >&2
    exit 1
fi

echo ""
echo "=== Setup complete! ==="
echo "Run readiness check: python3 scripts/verify_readiness.py"
