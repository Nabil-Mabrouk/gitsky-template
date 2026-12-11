"""Context hook Copier — résout le catalogue de modules du projet.

Équivalent réel du « _pre_generation » du livre : au lieu d'un script Python
lancé avant génération (style Cookiecutter), Copier expose un *context hook* qui
enrichit le contexte Jinja avant le rendu des fichiers.

La liste des flags est VENDORISÉE (copie autonome de `app.core.config`) car le
template génère depuis un checkout git où `src/backend` n'est pas importable. La
synchro générateur↔runtime est garantie par un test (test_generator_modules_match_backend).
"""

import re
import json
from pathlib import Path

import yaml

from copier_template_extensions import ContextHook

MODULE_FLAGS: tuple[str, ...] = (
    "module_admin",
    "module_onboarding",
    "module_tutorials",
    "module_security_middleware",
    "module_i18n",
    "module_agentic",
    "module_monetization_shop",
    "module_monetization_subscription",
    "module_fleet",
    "module_worker",
    "module_leads",
)

# Workers Gunicorn par défaut (Chap 21) — une simple valeur de configuration
# par projet, ajustable via `project.workers`, plus dérivée d'un palier.
DEFAULT_WORKERS = 2

# Plafond mémoire par défaut du conteneur worker (Chap 21) : ~1/6 de la RAM du
# VPS de la flotte (5,8 Go). Réglable par projet via `project.worker_memory`.
DEFAULT_WORKER_MEMORY = "1g"

# Types config.yaml -> expression de colonne SQLAlchemy.
_SA_TYPES: dict[str, str] = {
    "str": "String",
    "text": "Text",
    "int": "Integer",
    "bool": "Boolean",
    "float": "Float",
    "datetime": "DateTime(timezone=True)",
}


def _as_obj(value, default):
    """Normalise une réponse Copier en objet Python.

    Via `--data-file config.yaml`, Copier fournit déjà des listes/dicts. Via
    `--data key=...`, la valeur arrive comme chaîne : on la parse en YAML.
    """
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return yaml.safe_load(value) or default
    return value


def _pluralize(name: str) -> str:
    """Nom de table à partir du nom de modèle (Company -> companies)."""
    lower = name.lower()
    if lower.endswith("y") and (len(lower) < 2 or lower[-2] not in "aeiou"):
        return lower[:-1] + "ies"
    if lower.endswith(("s", "x", "z", "ch", "sh")):
        return lower + "es"
    return lower + "s"


def _resolve_domain_routes(domain_routes: list) -> list:
    """Dérive un nom de routeur (identifiant Python) depuis le préfixe.

    Ex. { prefix: /api/pains } -> name "pains" -> `pains_router`.
    """
    resolved = []
    for route in domain_routes:
        prefix = route.get("prefix", "/")
        last = prefix.rstrip("/").split("/")[-1] or "root"
        name = re.sub(r"\W", "_", last) or "root"
        resolved.append(
            {"prefix": prefix, "name": name, "handlers": route.get("handlers", "")}
        )
    return resolved


def _resolve_domain_models(data_models: list) -> list:
    """Enrichit chaque modèle avec son nom de table et ses colonnes SQLAlchemy."""
    resolved = []
    for model in data_models:
        fields = [
            {"name": fname, "column": _SA_TYPES.get(ftype, "String")}
            for fname, ftype in (model.get("fields") or {}).items()
        ]
        resolved.append(
            {
                "name": model["name"],
                "table": _pluralize(model["name"]),
                "fields": fields,
            }
        )
    return resolved


class ModuleResolver(ContextHook):
    def hook(self, context: dict) -> None:
        # Dérive les valeurs plates depuis le bloc imbriqué `project` du livre.
        project = _as_obj(context.get("project"), {}) or {}
        project_name = project.get("name", "mon-projet")
        context["project_name"] = project_name
        context["project_domain"] = (
            project.get("domain") or f"{project_name}.mystudio.com"
        )
        context["gunicorn_workers"] = project.get("workers", DEFAULT_WORKERS)

        # SEO (Chap 10, audit du 2026-12-07) : identité du site dans le HTML de
        # base (titre, description, image de partage). Sans `project.title`,
        # le titre retombe sur le nom technique — ce qui rendait les projets
        # invisibles (« 0-hl », « st-h2o » dans les résultats).
        context["site_name"] = str(project.get("title") or project_name).strip()
        context["site_title"] = context["site_name"]
        if project.get("tagline"):
            context["site_title"] = f"{context['site_name']} — {str(project['tagline']).strip()}"
        context["site_description"] = str(project.get("description") or "").strip()
        # Langue du site (<html lang>) : 0-hl est en anglais, le châssis
        # déclarait « fr » pour tous — Google s'en sert pour choisir à qui
        # proposer la page.
        site_lang = str(project.get("lang") or "fr").strip()
        if not re.fullmatch(r"[a-z]{2}(-[A-Z]{2})?", site_lang):
            raise ValueError(f"project.lang invalide : {site_lang!r} (ex. fr, en, fr-FR)")
        context["site_lang"] = site_lang
        og_image = str(project.get("og_image") or "").strip()
        if og_image and not re.fullmatch(r"(https://|/)\S+", og_image):
            raise ValueError(
                f"project.og_image invalide : {og_image!r} (URL https:// ou chemin /...)"
            )
        # Les aperçus de partage exigent une URL absolue.
        if og_image.startswith("/"):
            og_image = f"https://{context['project_domain']}{og_image}"
        context["og_image"] = og_image

        # Stockage de fichiers (demande wavora C1, 2026-11-29) : volume nommé
        # `app_data` monté sur /data (GITSKY_DATA_DIR) pour backend ET worker,
        # persistant entre déploiements et sauvegardé par backup-fleet.sh
        # (qui archive tous les volumes nommés du projet). Opt-in.
        context["data_volume"] = bool(project.get("data_volume", False))

        # Plafond mémoire du worker (2026-11-29) : un job gourmand ne doit
        # jamais faire tuer le Postgres partagé ou un autre projet. Valeur
        # Compose (`512m`, `1536m`, `2g`) ; tout autre format est refusé.
        worker_memory = str(project.get("worker_memory", DEFAULT_WORKER_MEMORY)).strip().lower()
        if not re.fullmatch(r"[1-9][0-9]*[mg]", worker_memory):
            raise ValueError(
                f"project.worker_memory invalide : {worker_memory!r} (ex. 1g, 1536m)"
            )
        context["worker_memory"] = worker_memory

        # db_name : identifiant PostgreSQL valide (pas de tiret).
        # secret_key / postgres_password : plus générés ici — ce sont de vraies
        # questions Copier (voir copier.yml) depuis que la génération à chaque
        # invocation (y compris `update`) cassait la base/session de chaque
        # projet à chaque propagation de fix du chassis.
        context["db_name"] = re.sub(r"\W", "_", project_name)

        # Catalogue de modules à plat (Chap 2) : chaque flag est un booléen
        # indépendant, activé explicitement par `modules` (clés courtes, sans
        # le préfixe module_) — absent = False, aucun profil ne le pré-remplit.
        overrides = _as_obj(context.get("modules"), {})
        resolved: dict[str, bool] = {
            flag: bool(overrides.get(flag.removeprefix("module_"), False))
            for flag in MODULE_FLAGS
        }
        context["resolved_modules"] = resolved

        # Scaffolding métier : app/domain/ depuis data_models et domain_routes.
        context["domain_models"] = _resolve_domain_models(
            _as_obj(context.get("data_models"), [])
        )
        context["domain_routers"] = _resolve_domain_routes(
            _as_obj(context.get("domain_routes"), [])
        )

        # Branding : garantit les 3 clés même si le branding fourni est partiel.
        branding = _as_obj(context.get("branding"), {})
        context["branding"] = {
            "primary_color": "#4F46E5",
            "primary_foreground": "#FFFFFF",
            "font_family": "Inter",
            "display_font_family": "Inter",
            **(branding or {}),
        }

        # Vitrine : garantit skin + liste de blocs (Chap 24).
        landing = _as_obj(context.get("landing"), {}) or {}
        context["landing"] = {
            "skin": landing.get("skin", "clean"),
            "blocks": landing.get("blocks", []),
            "hero_image": landing.get("hero_image", ""),
        }

        # Le catalogue est partagé avec le frontend : une seule liste de styles.
        design = _as_obj(context.get("design"), {}) or {}
        catalog = json.loads((Path(__file__).resolve().parents[1] / "template/frontend/src/design/catalog.json").read_text("utf-8"))
        style = design.get("style", "legacy")
        version = design.get("version", 1)
        if style != "legacy" and not any(s["id"] == style and s["version"] == version for s in catalog):
            raise ValueError(f"Style ou version de design inconnu : {style}@{version}")
        effects = design.get("effects", "essential")
        if effects not in ("essential", "enhanced"):
            raise ValueError("design.effects doit être essential ou enhanced")
        content = design.get("content", {})
        if style != "legacy":
            for key in ("brand", "eyebrow", "headline", "accent", "description", "primary", "secondary", "chapters", "features", "faq", "closing", "footer", "scene_labels"):
                if not content.get(key):
                    raise ValueError(f"design.content.{key} est requis pour {style}")
            for key in ("primary", "secondary"):
                action = content[key]
                if not action.get("label") or action.get("target") not in ("#workflow", "#architecture", "#start"):
                    raise ValueError(f"design.content.{key} nécessite label et une ancre #workflow, #architecture ou #start")
            for key, fields in (("chapters", ("title", "description", "label", "lines")), ("features", ("title", "description")), ("faq", ("question", "answer"))):
                if not isinstance(content[key], list) or not all(isinstance(item, dict) and all(item.get(f) for f in fields) for item in content[key]):
                    raise ValueError(f"design.content.{key} : éléments incomplets")
            if len(content["scene_labels"]) != 3 or not all(isinstance(label, str) for label in content["scene_labels"]):
                raise ValueError("design.content.scene_labels nécessite trois libellés")
            if not all(content["closing"].get(k) for k in ("headline", "description")):
                raise ValueError("design.content.closing nécessite headline et description")
        context["design"] = {"style": style, "version": version, "effects": effects, "content": content,
                             "brief": design.get("brief", "À compléter avec l’audience, la promesse et les preuves du projet.")}

        appearance = design.get("appearance")
        if appearance:
            if not isinstance(appearance, dict) or set(appearance) - {"colors", "heading_font", "body_font"}:
                raise ValueError("Personnalisation du design invalide")
            selected = next(s for s in catalog if s["id"] == style and s["version"] == version)
            allowed = {slot["key"] for slot in selected.get("customization", {}).get("colors", [])}
            colors = appearance.get("colors", {})
            if not isinstance(colors, dict) or any(key not in allowed or not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value) for key, value in colors.items()):
                raise ValueError("Couleur de design invalide")
            if any(appearance.get(key, "default") not in ("default", "sans", "serif", "humanist", "mono") for key in ("heading_font", "body_font")):
                raise ValueError("Police de design inconnue")
            context["design"]["appearance"] = appearance
