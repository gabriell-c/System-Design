"""P3.2.1 — Scaffold IaC honesto (Terraform HCL / CDK TypeScript).

R7 (plan "Doc viva + IaC") — reescrita: a única API é
`generate_iac(nodes, edges, format)`; `files` traz HCL/TS em TEXT (fim do
dict-falso), `unmapped` explícito (fim do `continue` silencioso), dedup de
nomes determinístico (`_2`, `_3`), S3 sem `acl` deprecada (public access
block completo), SG/LB referenciando `var.vpc_id` (fim do
`${aws_vpc.main.id}` fantasma) e `warning` pt-BR em README-scaffold.md.

As antigas `map_catalog_to_tf` / `generate_tf_module` /
`generate_cdk_stack` foram REMOVIDAS — grep provou zero consumidores fora
deste módulo (o serviço era 100% morto). `edges` não é consumido de
propósito: wiring dependente entre recursos gerados é roadmap documentado
(fora de escopo).
"""

from __future__ import annotations

import re
from typing import Any

IAC_FORMATS: tuple[str, ...] = ("tf", "cdk")

IAC_WARNING = "Scaffold automático — não é Terraform/CDK validado; revisar antes de aplicar em produção."

TF_MAIN_FILE = "main.tf"
TF_VARIABLES_FILE = "variables.tf"
TF_README_FILE = "README-scaffold.md"
CDK_STACK_FILE = "stack.ts"
CDK_STACK_CLASS = "ScaffoldStack"

DEFAULT_K8S_VERSION = "1.28"
DEFAULT_LAMBDA_RUNTIME = "python3.11"
DEFAULT_LAMBDA_HANDLER = "index.handler"
# F5 — fallback do runtime CDK quando `cfg.runtime` vazio/inválido: o
# DEFAULT_LAMBDA_RUNTIME ("python3.11") vira a constante `Runtime.PYTHON3_11`
# (convenção do módulo: `re.sub("[^0-9A-Za-z]+", "_", ...).upper()`).
CDK_DEFAULT_LAMBDA_RUNTIME_CONST = "PYTHON3_11"
DEFAULT_CIDR_BLOCK = "10.0.0.0/16"
DEFAULT_ALLOCATED_STORAGE_GB = 20
DEFAULT_REGION = "sa-east-1"
DEFAULT_AZURE_LOCATION = "brasil-south"

# Curadoria de catalogId → recurso Terraform (~30 ids; expansão é roadmap,
# compensada pelo campo `unmapped`).
TF_CATALOG_MAP: dict[str, dict[str, Any]] = {
    # AWS Compute
    "cloud-aws-ecs": {"provider": "aws", "resource": "aws_ecs_cluster", "module": "ecs"},
    "cloud-aws-eks": {"provider": "aws", "resource": "aws_eks_cluster", "module": "eks"},
    "cloud-aws-lambda": {"provider": "aws", "resource": "aws_lambda_function", "module": "lambda"},
    "cloud-aws-ec2": {"provider": "aws", "resource": "aws_instance", "module": "ec2"},
    "cloud-aws-fargate": {"provider": "aws", "resource": "aws_ecs_task_definition", "module": "ecs"},
    # AWS Database
    "db-postgres": {"provider": "aws", "resource": "aws_db_instance", "module": "rds"},
    "db-mysql": {"provider": "aws", "resource": "aws_db_instance", "module": "rds", "defaults": {"engine": "mysql"}},
    "db-redis": {"provider": "aws", "resource": "aws_elasticache_cluster", "module": "elasticache"},
    "db-dynamodb": {"provider": "aws", "resource": "aws_dynamodb_table", "module": "dynamodb"},
    "db-redshift": {"provider": "aws", "resource": "aws_redshift_cluster", "module": "redshift"},
    # AWS Network
    "cloud-aws-vpc": {"provider": "aws", "resource": "aws_vpc", "module": "vpc"},
    "cloud-aws-alb": {"provider": "aws", "resource": "aws_lb", "module": "lb"},
    "cloud-aws-nlb": {"provider": "aws", "resource": "aws_lb", "module": "lb"},
    "cloud-aws-cf": {"provider": "aws", "resource": "aws_cloudfront_distribution", "module": "cloudfront"},
    "net-aws-nat": {"provider": "aws", "resource": "aws_nat_gateway", "module": "vpc"},
    "net-aws-tgw": {"provider": "aws", "resource": "aws_ec2_transit_gateway", "module": "vgw"},
    # AWS Security
    "sec-sg": {"provider": "aws", "resource": "aws_security_group", "module": "security"},
    "sec-iam-role": {"provider": "aws", "resource": "aws_iam_role", "module": "iam"},
    "sec-kms-key": {"provider": "aws", "resource": "aws_kms_key", "module": "kms"},
    "sec-waf": {"provider": "aws", "resource": "aws_wafv2_web_acl", "module": "waf"},
    # AWS Storage
    "cloud-aws-s3": {"provider": "aws", "resource": "aws_s3_bucket", "module": "s3"},
    # Azure Compute
    "cloud-azure-vm": {"provider": "azurerm", "resource": "azurerm_linux_virtual_machine", "module": "compute"},
    "cloud-azure-appsvc": {"provider": "azurerm", "resource": "azurerm_linux_web_app", "module": "appservice"},
    "cloud-azure-containerapps": {"provider": "azurerm", "resource": "azurerm_container_app", "module": "containerapps"},
    # Azure Database
    "db-azure-sql": {"provider": "azurerm", "resource": "azurerm_sql_database", "module": "sql"},
    "db-azure-cache": {"provider": "azurerm", "resource": "azurerm_redis_cache", "module": "cache"},
    # GCP Compute
    "cloud-gcp-gce": {"provider": "google", "resource": "google_compute_instance", "module": "compute"},
    "cloud-gcp-gke": {"provider": "google", "resource": "google_container_cluster", "module": "container"},
    # Custom (implementação manual — nota, não recurso gerado)
    "be-fastapi": {"provider": "custom", "resource": "null_resource", "module": None, "note": "Custom implementation required"},
    "be-nest": {"provider": "custom", "resource": "null_resource", "module": None, "note": "Custom implementation required"},
    "int-kafka": {"provider": "custom", "resource": "null_resource", "module": None, "note": "Use MSK or Confluent"},
    "obs-prometheus": {"provider": "custom", "resource": "null_resource", "module": None, "note": "Use managed Prometheus or self-hosted"},
}

# Construtos CDK curados: resource → (pacote, alias do import, construto).
# O resto do mapa TF não tem construto CDK e vira `unmapped` no formato cdk.
# O alias `lambda_` evita o identificador `lambda` no TypeScript.
_CDK_CONSTRUCTS: dict[str, tuple[str, str, str]] = {
    "aws_ecs_cluster": ("ecs", "ecs", "Cluster"),
    "aws_eks_cluster": ("eks", "eks", "Cluster"),
    "aws_s3_bucket": ("s3", "s3", "Bucket"),
    "aws_lambda_function": ("lambda", "lambda_", "Function"),
}
_CDK_CLUSTER_CONSTRUCTS = {"Cluster"}  # ecs/eks — exigem VPC placeholder (R7a)
_CDK_VPC_PACKAGE = "ec2"

# Recursos TF que referenciam `var.vpc_id` (R7d — fim do fantasma
# `${aws_vpc.main.id}`).
_TF_VPC_REF_RESOURCES = {"aws_security_group", "aws_lb"}

_PROVIDER_SOURCES: dict[str, tuple[str, str]] = {
    "aws": ("hashicorp/aws", "~> 5.0"),
    "azurerm": ("hashicorp/azurerm", "~> 4.0"),
    "google": ("hashicorp/google", "~> 6.0"),
}


def generate_iac(nodes: list[dict], edges: list[dict], format: str) -> dict[str, Any]:
    """Gera o scaffold IaC (R7).

    Contrato: `{format, files: {filename: text}, unmapped: [{catalog_id,
    label}], notes: str[], warning: str}`. `edges` não é consumido de
    propósito (wiring dependente = roadmap). `format` fora de
    `IAC_FORMATS` → ValueError (a rota responde 422 pt-BR antes de chegar
    aqui).
    """
    if format not in IAC_FORMATS:
        raise ValueError(f"format '{format}' inválido — esperado 'tf' ou 'cdk'")
    if format == "tf":
        return _generate_tf(nodes)
    return _generate_cdk(nodes)


# ---------------------------------------------------------------------------
# Helpers compartilhados
# ---------------------------------------------------------------------------


def _node_data(node: Any) -> dict[str, Any]:
    if not isinstance(node, dict):
        return {}
    data = node.get("data")
    return data if isinstance(data, dict) else {}


def _node_label(node: Any) -> str:
    data = _node_data(node)
    fallback = str(node.get("id")) if isinstance(node, dict) and node.get("id") else "recurso"
    return str(data.get("label") or fallback)


def _dedup_name(base: str, used: set[str]) -> str:
    """R7b: mesma safe_label 2× → sufixos `_2`, `_3` (dedup determinístico)."""
    name = base
    suffix = 2
    while name in used:
        name = f"{base}_{suffix}"
        suffix += 1
    used.add(name)
    return name


def _hcl_name(label: str) -> str:
    """Identificador HCL: minúsculo, só [a-z0-9_] (1ª char alfa)."""
    safe = re.sub(r"[^a-z0-9_]+", "_", label.lower()).strip("_")
    return safe or "recurso"


def _cdk_construct_id(label: str) -> str:
    """Id de construto CDK: TitleCase sem separadores (ex.: 'SG Web' → 'SgWeb')."""
    safe = re.sub(r"[^A-Za-z0-9]+", "", label.title())
    return safe or "Recurso"


def _unmapped_note(count: int, catalog_ids: list[str], phrase: str) -> str:
    ids = ", ".join(f"`{cid}`" for cid in catalog_ids)
    return f"{count} {phrase} ({ids}) — ver `unmapped`."


def _hcl_str(value: Any) -> str:
    """F5 — conteúdo de literal de string HCL (entre aspas duplas) escapado:
    `\\` → `\\\\`, `"` → `\\"`, newline → sequência literal de 4 chars `\\n`,
    tab → `\\t`. Labels/configs do usuário nunca quebram a parse do HCL."""
    s = str(value)
    s = s.replace("\\", "\\\\")
    s = s.replace('"', '\\"')
    s = s.replace("\n", "\\n")
    s = s.replace("\t", "\\t")
    return s


def _ts_str(value: Any) -> str:
    """F5 — mesmo conjunto de escapes de `_hcl_str` para literais de string do
    TypeScript (stack.ts). Aspas simples/tuplas não aparecem nos pontos de
    injeção do scaffold; os escapes de backslash/aspas/newline/tab bastam."""
    return _hcl_str(value)


def _cfg_str(cfg: dict[str, Any], key: str, default: str) -> str:
    """Valor de config como string não-vazia (F5): valor ausente, vazio ou
    só-branco → default nomeado (ex.: runtime vazio → `python3.11`)."""
    raw = cfg.get(key)
    s = str(raw).strip() if raw is not None else ""
    return s or default


# ---------------------------------------------------------------------------
# Terraform (HCL em texto)
# ---------------------------------------------------------------------------


def _generate_tf(nodes: list[dict]) -> dict[str, Any]:
    resources: list[dict[str, Any]] = []
    unmapped: list[dict[str, str]] = []
    custom: list[str] = []
    providers: list[str] = []
    used_by_type: dict[str, set[str]] = {}

    for node in nodes:
        data = _node_data(node)
        catalog_id = str(data.get("catalogId") or "")
        label = _node_label(node)
        mapping = TF_CATALOG_MAP.get(catalog_id)
        if mapping is None:
            # R7e: nó COM catalogId fora do mapa (inclui custom/pat-*) →
            # `unmapped` (fim do `continue` em silêncio).
            if catalog_id:
                unmapped.append({"catalog_id": catalog_id, "label": label})
            continue
        if mapping["provider"] == "custom":
            custom.append(f"{label} ({mapping.get('note') or 'implementação personalizada'})")
            continue
        provider = str(mapping["provider"])
        resource_type = str(mapping["resource"])
        if provider not in providers:
            providers.append(provider)
        cfg = data.get("config")
        resources.append(
            {
                "provider": provider,
                "type": resource_type,
                "name": _dedup_name(_hcl_name(label), used_by_type.setdefault(resource_type, set())),
                "label": label,
                "cfg": cfg if isinstance(cfg, dict) else {},
                "mapping": mapping,
            }
        )

    notes = _tf_notes(resources, unmapped, custom)
    needs_vpc = any(resource["type"] in _TF_VPC_REF_RESOURCES for resource in resources)
    files = {
        TF_MAIN_FILE: _tf_main_text(providers, resources),
        TF_VARIABLES_FILE: _tf_variables_text(needs_vpc),
        TF_README_FILE: _tf_readme_text(resources, unmapped, notes, needs_vpc),
    }
    return {"format": "tf", "files": files, "unmapped": unmapped, "notes": notes, "warning": IAC_WARNING}


def _tf_notes(resources: list[dict[str, Any]], unmapped: list[dict[str, str]], custom: list[str]) -> list[str]:
    """R7e: 1 linha de nota por categoria presente."""
    notes: list[str] = []
    if unmapped:
        notes.append(_unmapped_note(len(unmapped), [u["catalog_id"] for u in unmapped], "recurso(s) fora do catálogo Terraform"))
    if custom:
        notes.append(f"Implementação manual ({len(custom)}): " + "; ".join(custom) + ".")
    if any(resource["provider"] == "azurerm" for resource in resources):
        notes.append("azurerm: crie o resource group antes do apply (o scaffold não o declara).")
    if any(resource["type"] == "aws_iam_role" for resource in resources):
        notes.append("aws_iam_role: preencher `assume_policy_document` antes do apply.")
    return notes


def _tf_main_text(providers: list[str], resources: list[dict[str, Any]]) -> str:
    lines: list[str] = ["terraform {", '  required_version = ">= 1.3"', ""]
    if providers:
        lines.append("  required_providers {")
        for provider in providers:
            source, version = _PROVIDER_SOURCES[provider]
            lines += [
                f"    {provider} = {{",
                f'      source  = "{source}"',
                f'      version = "{version}"',
                "    }",
            ]
        lines.append("  }")
    lines.append("}")
    for provider in providers:
        lines += ["", f'provider "{provider}" {{', "  region = var.region", "}"]
    text = "\n".join(lines) + "\n"
    for resource in resources:
        block = [f'resource "{resource["type"]}" "{resource["name"]}" {{']
        block += [f"  {line}" for line in _tf_resource_body(resource)]
        block.append("}")
        text += "\n" + "\n".join(block) + "\n"
    if not resources:
        text += "\n# Nenhum recurso mapeado para este grafo — ver README-scaffold.md.\n"
    return text


def _tf_resource_body(resource: dict[str, Any]) -> list[str]:
    """Corpo HCL do recurso — aspas/valores literais (HCL sintaticamente
    válido; validação semântica é o papel do `warning`)."""
    label = resource["label"]
    slug = re.sub(r"[^a-z0-9-]+", "-", label.lower()).strip("-") or "recurso"
    cfg = resource["cfg"]
    defaults = resource["mapping"].get("defaults") or {}
    resource_type = resource["type"]

    if resource_type == "aws_s3_bucket":
        # R7c: fim do `acl = "private"` (deprecado) → public access block
        # completo (padrão atual AWS).
        return [
            f'bucket = "{slug}-bucket"',
            "public_access_block_config {",
            "  block_public_acls = true",
            "  block_public_policy = true",
            "  ignore_public_acls = true",
            "  restrict_public_buckets = true",
            "}",
        ]
    if resource_type == "aws_lambda_function":
        # F5: label/configs escapados (aspa/newline não quebram a parse).
        runtime = _cfg_str(cfg, "runtime", DEFAULT_LAMBDA_RUNTIME)
        handler = _cfg_str(cfg, "handler", DEFAULT_LAMBDA_HANDLER)
        return [
            f'function_name = "{_hcl_str(label)}"',
            f'runtime = "{_hcl_str(runtime)}"',
            f'handler = "{_hcl_str(handler)}"',
        ]
    if resource_type == "aws_db_instance":
        engine = _cfg_str(cfg, "engine", str(defaults.get("engine", "postgres")))
        return [
            f'identifier = "{slug}"',
            f'engine = "{_hcl_str(engine)}"',
            f"allocated_storage = {cfg.get('allocated_storage', DEFAULT_ALLOCATED_STORAGE_GB)}",
        ]
    if resource_type == "aws_elasticache_cluster":
        return [f'cluster_id = "{slug}"', 'engine = "redis"']
    if resource_type == "aws_dynamodb_table":
        return [f'name = "{slug}"', 'billing_mode = "PAY_PER_REQUEST"', 'hash_key = "id"']
    if resource_type == "aws_ecs_cluster":
        return [f'name = "{slug}"']
    if resource_type == "aws_eks_cluster":
        k8s_version = _cfg_str(cfg, "k8s_version", DEFAULT_K8S_VERSION)
        return [f'name = "{slug}"', f'version = "{_hcl_str(k8s_version)}"']
    if resource_type == "aws_vpc":
        cidr = _cfg_str(cfg, "cidr", DEFAULT_CIDR_BLOCK)
        return [f'cidr_block = "{_hcl_str(cidr)}"']
    if resource_type in {"aws_lb", "aws_security_group"}:
        # R7d: VPC via variável (fim do `${aws_vpc.main.id}` fantasma).
        return [f'name = "{slug}"', "description = \"Scaffold Archia\"", "vpc_id = var.vpc_id"]
    if resource_type == "aws_nat_gateway":
        return ['tags = { "managed_by" = "archia-scaffold" }']
    if resource_type in {"aws_ec2_transit_gateway", "aws_iam_role", "aws_kms_key"}:
        return [f'description = "{_hcl_str(label)}"']
    if resource_type == "aws_wafv2_web_acl":
        return [f'name = "{slug}"', 'default_rule_action = "allow"', "default_capacity = 100"]
    if resource_type == "aws_redshift_cluster":
        return [f'cluster_identifier = "{slug}"', 'node_type = "dc2.large"']
    if resource_type == "aws_cloudfront_distribution":
        return ['comment = "Scaffold Archia"']
    if resource_type == "aws_instance":
        return ['ami = "ami-placeholder"', 'instance_type = "t3.micro"']
    if resource_type == "azurerm_linux_virtual_machine":
        return [f'name = "{slug}"', f'location = "{DEFAULT_AZURE_LOCATION}"', 'size = "Standard_B2s"']
    if resource_type in {"azurerm_linux_web_app", "azurerm_container_app"}:
        return [f'name = "{slug}"', f'location = "{DEFAULT_AZURE_LOCATION}"']
    if resource_type == "azurerm_sql_database":
        return [f'name = "{slug}"', 'sku_name = "S0"', f'location = "{DEFAULT_AZURE_LOCATION}"']
    if resource_type == "azurerm_redis_cache":
        return [f'name = "{slug}"', 'capacity = "C0"', 'family = "C"', f'location = "{DEFAULT_AZURE_LOCATION}"']
    if resource_type == "google_compute_instance":
        return [f'name = "{slug}"', 'machine_type = "e2-medium"']
    if resource_type == "google_container_cluster":
        return [f'name = "{slug}"', "initial_node_count = 1"]
    return ['tags = { "managed_by" = "archia-scaffold" }']


def _tf_variables_text(needs_vpc: bool) -> str:
    lines = [
        "# Variáveis do scaffold Archia — revisar/preencher antes de `terraform apply`.",
        'variable "region" {',
        "  type        = string",
        f'  default     = "{DEFAULT_REGION}"',
        '  description = "Região dos recursos gerados."',
        "}",
    ]
    if needs_vpc:
        lines += [
            "",
            'variable "vpc_id" {',
            "  type        = string",
            '  description = "VPC existente à qual os recursos de rede (SG/LB) serão anexados."',
            "}",
        ]
    return "\n".join(lines) + "\n"


def _tf_readme_text(
    resources: list[dict[str, Any]],
    unmapped: list[dict[str, str]],
    notes: list[str],
    needs_vpc: bool,
) -> str:
    variables = "`region`, `vpc_id`" if needs_vpc else "`region`"
    lines = [
        "# IaC scaffold — Terraform",
        "",
        f"> {IAC_WARNING}",
        "",
        "## Arquivos",
        "",
        f"- `main.tf` — providers + {len(resources)} recurso(s) gerado(s).",
        f"- `variables.tf` — variáveis placeholder ({variables}).",
        "- `README-scaffold.md` — este aviso + notas de revisão.",
    ]
    if unmapped:
        lines += ["", "## Não mapeado", ""]
        lines += [f"- `{u['catalog_id']}` — {u['label']} (fora do catálogo; revisar manualmente)." for u in unmapped]
    if notes:
        lines += ["", "## Notas", ""]
        lines += [f"- {note}" for note in notes]
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CDK (TypeScript em texto)
# ---------------------------------------------------------------------------


def _generate_cdk(nodes: list[dict]) -> dict[str, Any]:
    resources: list[dict[str, Any]] = []
    unmapped: list[dict[str, str]] = []
    used_ids: set[str] = set()

    for node in nodes:
        data = _node_data(node)
        catalog_id = str(data.get("catalogId") or "")
        label = _node_label(node)
        mapping = TF_CATALOG_MAP.get(catalog_id)
        construct = _CDK_CONSTRUCTS.get(mapping["resource"]) if mapping and mapping["provider"] == "aws" else None
        if construct is None:
            # Só recursos AWS com construto curado vira CDK; o resto é
            # `unmapped` (mesma regra de honestidade do R7e).
            if catalog_id:
                unmapped.append({"catalog_id": catalog_id, "label": label})
            continue
        pkg, alias, construct_name = construct
        cfg = data.get("config")
        resources.append(
            {
                "pkg": pkg,
                "alias": alias,
                "construct": construct_name,
                "type": mapping["resource"],
                "name": _dedup_name(_cdk_construct_id(label), used_ids),
                "label": label,
                "cfg": cfg if isinstance(cfg, dict) else {},
            }
        )

    needs_vpc = any(resource["construct"] in _CDK_CLUSTER_CONSTRUCTS for resource in resources)
    notes = _cdk_notes(unmapped, needs_vpc)
    files = {CDK_STACK_FILE: _cdk_stack_text(resources, needs_vpc)}
    return {"format": "cdk", "files": files, "unmapped": unmapped, "notes": notes, "warning": IAC_WARNING}


def _cdk_notes(unmapped: list[dict[str, str]], needs_vpc: bool) -> list[str]:
    notes: list[str] = []
    if unmapped:
        notes.append(_unmapped_note(len(unmapped), [u["catalog_id"] for u in unmapped], "recurso(s) sem construto CDK curado"))
    if needs_vpc:
        notes.append("VPC placeholder gerada (ec2.Vpc) — trocar pela VPC existente antes do synth.")
    return notes


def _cdk_stack_text(resources: list[dict[str, Any]], needs_vpc: bool) -> str:
    """stack.ts — imports TS válidos SOMENTE dos construtos gerados (R7a)."""
    import_pairs: list[tuple[str, str]] = []
    for resource in resources:
        pair = (resource["pkg"], resource["alias"])
        if pair not in import_pairs:
            import_pairs.append(pair)
    if needs_vpc and not any(pkg == _CDK_VPC_PACKAGE for pkg, _ in import_pairs):
        import_pairs.append((_CDK_VPC_PACKAGE, _CDK_VPC_PACKAGE))

    lines = [
        f"// {IAC_WARNING}",
        "// Gerado pelo Archia — revisar antes de `cdk synth`.",
        "",
        'import * as cdk from "aws-cdk-lib";',
    ]
    for pkg, alias in import_pairs:
        lines.append(f'import * as {alias} from "aws-cdk-lib/aws-{pkg}";')
    lines += [
        "",
        f"export class {CDK_STACK_CLASS} extends cdk.Stack {{",
        "  constructor(scope: cdk.App, id: string, props?: cdk.StackProps) {",
        "    super(scope, id, props);",
        "",
    ]
    if needs_vpc:
        lines += [
            f'    const vpc = new {_CDK_VPC_PACKAGE}.Vpc(this, "Vpc", {{}});',
            "",
        ]
    for resource in resources:
        lines.extend(_cdk_resource_lines(resource))
    lines += ["  }", "}", ""]
    lines += [
        "// Síntese: `cdk synth` materializa a stack em cdk.out.",
        "const app = new cdk.App();",
        f'new {CDK_STACK_CLASS}(app, "scaffold");',
        "",
    ]
    return "\n".join(lines)


def _cdk_resource_lines(resource: dict[str, Any]) -> list[str]:
    alias = resource["alias"]
    name = resource["name"]
    cfg = resource["cfg"]
    slug = re.sub(r"[^a-z0-9-]+", "-", resource["label"].lower()).strip("-") or "recurso"
    construct = resource["construct"]

    if construct == "Bucket":
        return [
            f'    new {alias}.Bucket(this, "{name}", {{',
            "      removalPolicy: cdk.RemovalPolicy.RETAIN,",
            "    });",
        ]
    if construct == "Cluster" and resource["type"] == "aws_eks_cluster":
        version = _ts_str(_cfg_str(cfg, "k8s_version", DEFAULT_K8S_VERSION))
        return [
            f'    new {alias}.Cluster(this, "{name}", {{',
            "      vpc,",
            f'      version: {alias}.Version.of("{version}"),',
            "    });",
        ]
    if construct == "Cluster":
        return [f'    new {alias}.Cluster(this, "{name}", {{', "      vpc,", "    });"]
    if construct == "Function":
        # F5 — runtime: valor do cfg não-vazio; const vazia/inválida → fallback
        # nomeado (Runtime.PYTHON3_11 = DEFAULT_LAMBDA_RUNTIME "python3.11").
        raw_runtime = _cfg_str(cfg, "runtime", DEFAULT_LAMBDA_RUNTIME)
        runtime_const = (
            re.sub(r"[^0-9A-Za-z]+", "_", raw_runtime.upper()).strip("_")
            or CDK_DEFAULT_LAMBDA_RUNTIME_CONST
        )
        handler = _ts_str(_cfg_str(cfg, "handler", DEFAULT_LAMBDA_HANDLER))
        return [
            f'    new {alias}.Function(this, "{name}", {{',
            f"      runtime: {alias}.Runtime.{runtime_const},",
            f'      handler: "{handler}",',
            f'      code: {alias}.Code.fromAsset("{slug}"),',
            "    });",
        ]
    return []
