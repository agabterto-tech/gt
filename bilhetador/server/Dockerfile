# --- Conversores para PDF (Ghostscript, GhostPCL e GhostXPS), compilados do código-fonte oficial ---
# Servem para visualizar no navegador as cópias das impressões (PostScript, PCL e XPS).
# Essa etapa fica em cache: só recompila quando a versão abaixo mudar (não use --no-cache à toa).
FROM python:3.13-slim AS ghostpdl
ARG GHOSTPDL_VERSION=10.06.0
ARG GHOSTPDL_TAG=gs10060
ARG GHOSTPDL_SHA256=80dd50abf5970f49140ca7c0c19475cc2707437f89e8a825e670ba101003f1d8
RUN apt-get update && apt-get install -y --no-install-recommends build-essential curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN curl -fsSL -o ghostpdl.tgz \
      "https://github.com/ArtifexSoftware/ghostpdl-downloads/releases/download/${GHOSTPDL_TAG}/ghostpdl-${GHOSTPDL_VERSION}.tar.gz" \
    && echo "${GHOSTPDL_SHA256}  ghostpdl.tgz" | sha256sum -c - \
    && tar xzf ghostpdl.tgz && cd "ghostpdl-${GHOSTPDL_VERSION}" \
    && ./configure --without-x --disable-cups --disable-gtk --disable-fontconfig --disable-dbus \
         --without-tesseract --without-libpaper >/dev/null \
    && make -j"$(nproc)" gs gpcl6 gxps >/dev/null \
    && install -m 755 bin/gs bin/gpcl6 bin/gxps /usr/local/bin/ \
    && strip /usr/local/bin/gs /usr/local/bin/gpcl6 /usr/local/bin/gxps

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=ghostpdl /usr/local/bin/gs /usr/local/bin/gpcl6 /usr/local/bin/gxps /usr/local/bin/
# Falha o build se algum conversor não rodar nesta imagem
RUN gs -q -dSAFER -dBATCH -dNOPAUSE -sDEVICE=pdfwrite -sOutputFile=/tmp/t.pdf -c "showpage" \
    && gpcl6 -h >/dev/null && gxps -h >/dev/null && rm -f /tmp/t.pdf
# Fonte com acentos para a pré-visualização das etiquetas (ZPL/EPL)
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY server/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server/app ./app
# Scripts do agente servidos em /agent/ para download direto nos servidores de impressão
COPY agent ./agent

RUN useradd --system --uid 10001 bilhetador \
    && mkdir -p /data/archive && chown bilhetador /data/archive && chmod 700 /data/archive
USER bilhetador
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--workers", "2"]
