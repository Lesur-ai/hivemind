# =============================================================================
# WAF Dockerfile — Caddy + Coraza WAF + OWASP CRS + Rate Limiting
# =============================================================================
# Build multi-stage :
# 1. Compile Caddy avec les plugins coraza-caddy et caddy-ratelimit via xcaddy
# 2. Image finale caddy:2-alpine avec le binaire custom
# =============================================================================

# Immutable supply-chain inputs, verified 2026-12-03: official Caddy v2.11.9
# multi-architecture indexes, Coraza Caddy v2.5.0 and the tested rate-limit
# commit. Keep image digests and plugin commits pinned when updating.

# Stage 1 : Build Caddy avec plugins
FROM caddy:2.11.9-builder@sha256:cda07fe9d82728c7ac44d844306d435e98131423dc7b114f05a8a8ecfff94707 AS builder

RUN xcaddy build \
    --with github.com/corazawaf/coraza-caddy/v2@55c03d45dc552b6bbb493908d1af5d8969e864e0 \
    --with github.com/mholt/caddy-ratelimit@5625512f24f6f59d6f64fb3aafe5eecff0b286db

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
