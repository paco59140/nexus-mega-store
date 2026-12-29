#!/bin/sh
# PUBLIE les images déjà construites et essayées, AMD64 et ARM64, sous un même nom. À lancer par le propriétaire du projet seulement.
# sh scripts/publier.sh docker.io/compte/nexus-mega-store-              montre ce qui serait fait, ne publie rien
# sh scripts/publier.sh docker.io/compte/nexus-mega-store- --publier    publie, après avoir retapé l'adresse
# Images attendues sur ce Docker : nexus-mega-store/PARTIE:VERSION et nexus-mega-store/PARTIE:VERSION-arm64
. "$(dirname "$0")/lib.sh"
TO=${1:-}; V=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' backend/nexus/__init__.py)
case "$TO" in */*) ;; *) die "indiquez le début du nom des images, par exemple docker.io/compte/nexus-mega-store-." ;; esac
if grep -q "Tous droits réservés" LICENSE; then die "aucune licence n'est choisie : publier ainsi n'autoriserait personne à utiliser NEXUS."; fi
for s in frontend backend docker-agent; do say "  $TO$s:$V  linux/amd64 linux/arm64"; done
[ "${2:-}" = --publier ] || { say "Rien n'a été publié."; exit 0; }
need_docker
for s in frontend backend docker-agent; do
  [ "$(docker image inspect -f '{{.Architecture}}' "nexus-mega-store/$s:$V")" = amd64 ] && [ "$(docker image inspect -f '{{.Architecture}}' "nexus-mega-store/$s:$V-arm64")" = arm64 ] || die "image $s absente ou d'une autre architecture."
done
printf "Retapez l'adresse pour rendre ces images publiques : "; read -r r || r=; [ "$r" = "$TO" ] || die "abandon, rien n'a été publié."
for s in frontend backend docker-agent; do
  docker tag "nexus-mega-store/$s:$V" "$TO$s:$V-amd64"; docker tag "nexus-mega-store/$s:$V-arm64" "$TO$s:$V-arm64"
  docker push -q "$TO$s:$V-amd64"; docker push -q "$TO$s:$V-arm64"
  docker buildx imagetools create -t "$TO$s:$V" "$TO$s:$V-amd64" "$TO$s:$V-arm64"
done
