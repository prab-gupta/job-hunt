# LaTeX smoke for the stock examples (upstream #968): cv/main_example.tex with lualatex
# (2 pages) and cover_letters/cover_example.tex with locked-down xelatex (1 page), each
# with an extractable text layer. Two TeX Live sources via BASE:
#   texlive/texlive:latest  - upstream TeX Live, engines preinstalled
#   debian:bookworm         - apt TeX Live 2022 (moderncv 2.3.1). texlive-fonts-extra is
#                             needed for fontawesome5, texlive-fonts-recommended for pzdr.
# Build from the repo root:
#   docker build --build-arg BASE=debian:bookworm -f .github/docker/latex-smoke.Dockerfile -t latex-smoke .
#   docker run --rm --network none latex-smoke
ARG BASE=texlive/texlive:latest
FROM ${BASE}

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && if command -v lualatex >/dev/null && command -v xelatex >/dev/null; then \
      apt-get install -y --no-install-recommends poppler-utils python3; \
    else \
      apt-get install -y --no-install-recommends poppler-utils python3 \
        texlive-luatex texlive-xetex texlive-latex-extra texlive-fonts-extra texlive-fonts-recommended; \
    fi \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /work
COPY cv/main_example.tex cv/
COPY cover_letters/ cover_letters/
COPY tools/verify_pdf.py tools/

CMD set -e; \
  cd /work/cv && lualatex -interaction=nonstopmode -halt-on-error main_example.tex; \
  cd /work/cover_letters && openin_any=p openout_any=p \
    xelatex -no-shell-escape -interaction=nonstopmode -halt-on-error cover_example.tex; \
  cd /work; \
  python3 tools/verify_pdf.py cv/main_example.pdf --pages 2 --min-chars 200; \
  python3 tools/verify_pdf.py cover_letters/cover_example.pdf --pages 1 --min-chars 200; \
  echo 'latex-smoke: OK'
