# =============================================================================
# WAF Dockerfile — Caddy + Coraza WAF + OWASP CRS + Rate Limiting
# =============================================================================
# Build multi-stage :
# 1. Compile Caddy avec les plugins coraza-caddy et caddy-ratelimit via xcaddy
# 2. Image finale caddy:2-alpine avec le binaire custom
# =============================================================================

# Immutable supply-chain inputs, verified 2026-12-27: official Caddy v2.11.9
# multi-architecture indexes, Coraza Caddy (commit after v2.7.1) and the tested
# rate-limit commit. Keep image digests and plugin commits pinned when updating.
# This Coraza Caddy commit brings Coraza v3.9.0 and its recommended rules (#4362).
# It also moves the CRS to v4.31.0, whose file-name list refuses ordinary text
# such as "pyproject.toml" or ".claude": the replacement keeps the 4.25 line, at
# v4.25.3 (#4374). Upstream publishes that line as the "lts" module, with other
# rule paths: both are renamed below to the paths every Caddyfile includes.
# Caddy v2.11.9 requires older x/net and compress modules, and its Alpine image
# still carries older system packages: both are moved to corrected exact versions
# below (#4370). Remove each entry once the pinned upstream release includes it.

# Stage 1 : Build Caddy avec plugins
FROM caddy:2.11.9-builder@sha256:409a9e515de42fb07fda78ac23b0c37f75d6a039858c399cad3de5c1c97eeeeb AS builder

RUN go mod download github.com/corazawaf/coraza-coreruleset/lts/v4@575003b5827f3e406b0065e6ac6e7304594b4a3c \
    && cd /go/pkg/mod/github.com/corazawaf/coraza-coreruleset/lts/v4@v4.25.3/rules \
    && chmod u+w . \
    && mv @owasp_crs_lts @owasp_crs \
    && mv @crs-setup-lts.conf.example @crs-setup.conf.example

RUN xcaddy build \
    --with github.com/corazawaf/coraza-caddy/v2@66d437b762c0d4d03539965a201745bd575b0d54 \
    --replace github.com/corazawaf/coraza-coreruleset/crs/v4=github.com/corazawaf/coraza-coreruleset/lts/v4@575003b5827f3e406b0065e6ac6e7304594b4a3c \
    --with github.com/mholt/caddy-ratelimit@5625512f24f6f59d6f64fb3aafe5eecff0b286db \
    --replace golang.org/x/net=golang.org/x/net@v0.65.0 \
    --replace github.com/klauspost/compress=github.com/klauspost/compress@v1.21.0

# Stage 2 : Image finale
FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0

# Copier le binaire Caddy custom (avec Coraza + Rate Limit)
COPY --from=builder /usr/bin/caddy /usr/bin/caddy

# RA-2 : exécuter Caddy en NON-root (le seul conteneur exposé publiquement
# tournait en root). On donne au binaire la capacité de binder des ports
# privilégiés (80/443 en prod TLS) via file-capability, et on approprie /data et
# /config (stockage des certificats Let's Encrypt) à l'uid non-root, pour que le
# mode TLS prod fonctionne aussi. NB : à build-tester avant déploiement.
RUN apk add --no-cache libcap=2.78-r0 \
        zlib=1.4-r0 \
        libcrypto3=3.5.10-r0 libssl3=3.5.10-r0 \
        busybox=1.37.0-r35 busybox-binsh=1.37.0-r35 ssl_client=1.37.0-r35 \
    && setcap cap_net_bind_service=+ep /usr/bin/caddy \
    && mkdir -p /data /config \
    && chown -R 10001:10001 /data /config

# Conserver une configuration exacte dans l'image. Le Compose produit peut la
# remplacer par son bind read-only pour les éditions opérateur, tandis que les
# exécutions sans ce bind utilisent ce fallback construit depuis le même SHA.
# La copie précède l'utilisateur non-root afin que Caddy puisse la lire.
COPY Caddyfile /etc/caddy/Caddyfile
# Sélecteur des limites de débit (#2883) : l'image applique toujours les zones.
COPY rate-limits.caddy /etc/caddy/rate-limits.caddy

USER 10001:10001
