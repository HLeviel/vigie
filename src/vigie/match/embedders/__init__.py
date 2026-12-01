"""Fournisseurs d'embeddings : un fichier par fournisseur, enregistrés dans ``base.REGISTRY``."""

from vigie.match.embedders.base import REGISTRY
from vigie.match.embedders.bedrock import BedrockEmbedder
from vigie.match.embedders.local import LocalEmbedder
from vigie.match.embedders.openrouter import create as create_openrouter

REGISTRY["local"] = LocalEmbedder
REGISTRY["bedrock"] = BedrockEmbedder
REGISTRY["openrouter"] = create_openrouter
