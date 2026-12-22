"""Modulo Contratos: contratos (criados uma vez) e as suas renovacoes (uma por periodo/ano), empresas e parceiros,
organizacao (reparticao -> seccao, com equipas ou utilizadores), fluxos de renovacao configuraveis com condicoes
baseadas no CCP, parametros (regras de negocio) com historico, calendario anual, dashboard, alertas e legislacao.

Conceitos:
  - Contrato: titulo, descricao, empresa (quem vende/fabrica), parceiro (opcional), unidade responsavel, quem trata
    (responsavel) e o gestor do contrato (quem assina), validade (meses) e datas de referencia sem ano (MM-DD),
    ambito (nacional, europeu, extracomunitario: estes dois sem IVA), pagamento e o fluxo por omissao.
  - Renovacao: o ano (as datas vem das de referencia do contrato), NPD, procedimento, valores sem/com IVA
    (IVA calculado pela taxa dos parametros, arredondado), encargos por ano (plurianual) e os passos do fluxo.
  - Fluxo: lista de passos; cada passo pode ter condicoes (todas ou qualquer) sobre os campos da renovacao
    (valor, duracao, procedimento, ambito...) comparados com um valor ou com um parametro (ex. limiar_arte).
    Passos cujas condicoes nao se verificam ficam "nao aplicavel" (com o motivo); recalculados quando os
    valores mudam, salvo os que foram alterados a mao.
  - Parametros: os limiares do CCP e regras internas (ex. parecer previo da ARTE a partir de 75 000 EUR), com
    a base legal, a data de inicio de vigencia e o historico das alteracoes.
"""
import datetime as dt
import hashlib
import json
import logging
import re
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET

from . import eventos, modulos, store

log = logging.getLogger(__name__)


class ErroContratos(Exception):
    pass


DATA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MMDD_RE = re.compile(r"^(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
CHAVE_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
COR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
USER_RE = re.compile(r"^[\w.@\\-]{1,64}$")

AMBITOS = {"nacional": "Nacional", "europeu": "Europeu (UE)", "extra": "Extracomunitário"}
PAGAMENTOS = {"anual": "Anual (paga-se cada ano)", "inicio": "Pago no 1.º ano (todo o período)",
              "plurianual": "Plurianual (encargos repartidos por ano)"}
OBJETOS = {"servicos": "Aquisição de serviços", "bens": "Aquisição/locação de bens", "misto": "Bens e serviços",
           "suporte": "Renovação de suporte (apenas)", "empreitada": "Empreitada de obras públicas"}
VALIDADES = {12: "1 ano", 24: "2 anos", 36: "3 anos", 48: "4 anos", 60: "5 anos"}
TIPOS_UNIDADE = {"direcao": "Direção / serviço", "reparticao": "Repartição", "seccao": "Secção", "outro": "Outra"}
TIPOS_ENTIDADE = {"empresa": "Empresa (vende / fabrica)", "parceiro": "Parceiro", "ambos": "Empresa e parceiro"}
ESTADOS_RENOV = {"por_iniciar": "Por iniciar", "em_curso": "Em curso", "concluida": "Concluída", "cancelada": "Cancelada"}
ESTADOS_PASSO = {"pendente": "Pendente", "em_curso": "Em curso", "feito": "Feito", "dispensado": "Dispensado"}

# Campos que as condicoes dos passos podem usar
CAMPOS = {
    "valor_sem_iva": ("Valor sem IVA (€)", "num"),
    "duracao_meses": ("Duração (meses)", "num"),
    "procedimento": ("Procedimento", "txt"),
    "ambito": ("Âmbito", "txt"),
    "objeto": ("Objeto", "txt"),
    "pagamento": ("Pagamento", "txt"),
    "tem_parceiro": ("Tem parceiro (1/0)", "num"),
}
OPERADORES = {">=": "≥", ">": ">", "<": "<", "<=": "≤", "==": "=", "!=": "≠", "em": "é um de", "fora": "não é nenhum de"}

# ---------------------------------------------------------------------------- valores iniciais (editaveis)
# (chave, nome, valor, unidade, base legal, vigente desde, notas)
PARAMETROS_PADRAO = [
    ("iva_taxa", "Taxa de IVA (contratos nacionais)", "23", "%", "Código do IVA, art. 18.º, n.º 1, c)", "", ""),
    ("iva_casas", "Arredondamento do valor com IVA (casas decimais: 2 = cêntimos, 0 = euros)", "2", "", "", "", ""),
    ("limiar_arte", "Parecer prévio da ARTE (eAvalia) a partir de", "75000", "€",
     "Parecer prévio vinculativo das despesas TIC (ARTE)", "", "Valor sem IVA. Antes: 20 000 €."),
    ("limiar_jurista", "Parecer jurídico a partir de", "130000", "€", "Regra interna", "", "Valor sem IVA."),
    ("limiar_ad_simplificado", "Ajuste direto em regime simplificado até", "5000", "€", "CCP, art. 128.º", "",
     "Confirmar o valor em vigor no CCP."),
    ("limiar_ajuste_direto", "Ajuste direto (bens e serviços) abaixo de", "75000", "€",
     "CCP, art. 20.º (redação do DL 177/2026)", "2026-10-01", "Antes: 20 000 €."),
    ("limiar_consulta_previa", "Consulta prévia (bens e serviços) abaixo de", "130000", "€",
     "CCP, art. 20.º (redação do DL 177/2026)", "2026-10-01", "Antes: 75 000 €."),
    ("limiar_ad_empreitada", "Ajuste direto (empreitadas) abaixo de", "150000", "€",
     "CCP, art. 19.º (redação do DL 177/2026)", "2026-10-01", "Antes: 30 000 €."),
    ("limiar_cp_empreitada", "Consulta prévia (empreitadas) abaixo de", "1000000", "€",
     "CCP, art. 19.º (redação do DL 177/2026)", "2026-10-01", "Antes: 150 000 €."),
    ("consulta_min_convidados", "Consulta prévia: n.º mínimo de entidades convidadas", "3", "",
     "CCP, art. 114.º", "", "Consulta prévia especial (fundos europeus, transformação digital...): 5."),
    ("limiar_contrato_escrito", "Contrato escrito obrigatório acima de", "10000", "€", "CCP, art. 95.º", "",
     "Ou quando a duração passa de 1 ano (passo do fluxo)."),
    ("limiar_joue", "Concurso com anúncio no JOUE a partir de (bens e serviços)", "216000", "€",
     "Limiares europeus (Diretiva 2014/24/UE)", "", "139 000 € para o Estado; confirmar a revisão bienal."),
]
# Historico inicial (para se ver a evolucao das regras): (chave, antigo, novo, base, vigente desde)
HISTORICO_PADRAO = [
    ("limiar_arte", "20000", "75000", "Parecer prévio das despesas TIC (ARTE)", ""),
    ("limiar_ajuste_direto", "20000", "75000", "DL 177/2026", "2026-10-01"),
    ("limiar_consulta_previa", "75000", "130000", "DL 177/2026", "2026-10-01"),
    ("limiar_ad_empreitada", "30000", "150000", "DL 177/2026", "2026-10-01"),
    ("limiar_cp_empreitada", "150000", "1000000", "DL 177/2026", "2026-10-01"),
]
# (chave, nome, base legal, parametro do limite, convidados, sugerir, ordem)
PROCEDIMENTOS_PADRAO = [
    ("simplificado", "Ajuste direto — regime simplificado", "CCP, arts. 128.º e 129.º", "limiar_ad_simplificado", 1, 1, 10),
    ("ajuste_direto", "Ajuste direto", "CCP, arts. 20.º e 112.º a 127.º", "limiar_ajuste_direto", 1, 1, 20),
    ("ad_tecnico", "Ajuste direto — competência técnica / software proprietário",
     "CCP, art. 24.º, n.º 1, al. e), ii) e iii) (motivos técnicos, direitos exclusivos)", "", 1, 0, 25),
    ("consulta_previa", "Consulta prévia", "CCP, arts. 20.º, 112.º e 114.º", "limiar_consulta_previa", 3, 1, 30),
    ("concurso_publico", "Concurso público", "CCP, arts. 130.º a 161.º", "", 0, 1, 40),
    ("concurso_limitado", "Concurso limitado por prévia qualificação", "CCP, arts. 162.º a 192.º", "", 0, 0, 50),
    ("acordo_quadro", "Ao abrigo de acordo-quadro (Consulta AQ)", "CCP, arts. 251.º a 259.º", "", 0, 0, 60),
    ("classificado", "Contrato classificado", "Confirmar a base legal aplicável", "", 3, 0, 70),
    ("competencia", "Por competência (despacho)", "Despacho de delegação de competências", "", 0, 0, 80),
]
# Ajuste direto por criterio material: so a empresa pode fornecer (software proprietario, direitos exclusivos)
PASSO_EXCLUSIVIDADE = {
    "nome": "Fundamentação da exclusividade (competência técnica)", "prazo_dias": 10,
    "base_legal": "CCP, art. 24.º, n.º 1, al. e), ii) e iii), e n.º 5",
    "descricao": "Justificar que só esta empresa pode prestar o serviço (software proprietário / direitos exclusivos) "
                 "e que não há alternativa razoável. Juntar a declaração de exclusividade do fabricante.",
    "cond": {"modo": "todas", "regras": [{"campo": "procedimento", "op": "==", "valor": "ad_tecnico", "param": ""}]},
}
INCLUSIVOS = {"limiar_ad_simplificado"}          # "ate" (<=); os outros sao "abaixo de" (<)


def _c(modo="todas", *regras):
    return {"modo": modo, "regras": [dict(zip(("campo", "op", "valor", "param"), r)) for r in regras]}


FLUXOS_PADRAO = [
    ("Aquisição TIC (CCP completo)", "Fluxo geral: cotação, parecer da ARTE pelo valor, FPP/NPD, procedimento, adjudicação, "
     "habilitação, contrato e fatura. Os passos que não se aplicam ficam dispensados automaticamente.", 1, [
        {"chave": "cotacao", "nome": "Pedido de cotação (sem compromisso)", "prazo_dias": 15,
         "descricao": "Pedir à empresa uma cotação para estimar o valor."},
        {"chave": "arte", "nome": "Parecer prévio da ARTE (eAvalia)", "prazo_dias": 30,
         "base_legal": "Parecer prévio das despesas TIC", "cond": _c("todas", ("valor_sem_iva", ">=", "", "limiar_arte"))},
        {"chave": "jurista", "nome": "Parecer jurídico", "prazo_dias": 15,
         "cond": _c("todas", ("valor_sem_iva", ">=", "", "limiar_jurista"))},
        {"chave": "fpp", "nome": "FPP — gerar o NPD", "prazo_dias": 10, "npd": True,
         "descricao": "Ficha do pedido de procedimento; o NPD é criado todos os anos."},
        {"chave": "exclusividade", **PASSO_EXCLUSIVIDADE},
        {"chave": "inicio", "nome": "Início de procedimento (decisão de contratar)", "prazo_dias": 10,
         "base_legal": "CCP, arts. 36.º a 38.º", "cond": _c("todas", ("procedimento", "!=", "simplificado", ""))},
        {"chave": "consulta_aq", "nome": "Consulta ao abrigo do acordo-quadro (Consulta AQ)", "prazo_dias": 20,
         "base_legal": "CCP, art. 259.º", "cond": _c("todas", ("procedimento", "==", "acordo_quadro", ""))},
        {"chave": "convites", "nome": "Convites (mínimo de entidades)", "prazo_dias": 15, "base_legal": "CCP, art. 114.º",
         "cond": _c("todas", ("procedimento", "em", "consulta_previa,classificado", ""))},
        {"chave": "adjudicacao", "nome": "Adjudicação", "prazo_dias": 15, "base_legal": "CCP, arts. 73.º a 79.º"},
        {"chave": "habilitacao", "nome": "Documentos de habilitação", "prazo_dias": 10, "base_legal": "CCP, arts. 81.º a 87.º",
         "cond": _c("todas", ("procedimento", "!=", "simplificado", ""))},
        {"chave": "contrato", "nome": "Contrato escrito", "prazo_dias": 20, "base_legal": "CCP, arts. 94.º e 95.º",
         "cond": _c("qualquer", ("duracao_meses", ">", "12", ""), ("valor_sem_iva", ">", "", "limiar_contrato_escrito"))},
        {"chave": "fatura", "nome": "Fatura e certificação (entrega do produto / licenças na plataforma)", "prazo_dias": 30},
    ]),
    ("Simples (pelo valor)", "Para valores baixos (ajuste direto simplificado): cotação, NPD, adjudicação e fatura.", 0, [
        {"chave": "cotacao", "nome": "Pedido de cotação (sem compromisso)", "prazo_dias": 15},
        {"chave": "fpp", "nome": "FPP — gerar o NPD", "prazo_dias": 10, "npd": True},
        {"chave": "adjudicacao", "nome": "Adjudicação / requisição", "prazo_dias": 10, "base_legal": "CCP, art. 128.º"},
        {"chave": "fatura", "nome": "Fatura e certificação", "prazo_dias": 30},
    ]),
]
LINKS_PADRAO = [
    ("Código dos Contratos Públicos (versão consolidada)", "https://diariodarepublica.pt/dr/legislacao-consolidada/decreto-lei/2008-34455475",
     "Legislação", "DL 18/2008 e alterações"),
    ("Diário da República", "https://diariodarepublica.pt", "Legislação", "Leis, decretos-lei, despachos"),
    ("Portal BASE (contratos públicos)", "https://www.base.gov.pt", "Plataformas", "Publicitação dos contratos"),
    ("ARTE — Agência para a Reforma Tecnológica do Estado", "https://www.arte.gov.pt", "Plataformas", "Pareceres prévios TIC"),
    ("eAvalia (parecer prévio)", "", "Plataformas", "Indicar o endereço usado pela organização"),
]
ALERTAS_PADRAO = {"dias": [180, 90, 60, 30], "responsavel": True, "gestor": True, "unidade": False, "emails": "",
                  "atrasados": True, "portal": True, "email": True}


def hoje() -> dt.date:
    return dt.date.today()


def _num(v, nome="valor") -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace("€", "").replace(" ", "").replace("\u00a0", "")
    if not s:
        return None
    if "," in s:                                  # 1.234,56 -> 1234.56
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        raise ErroContratos(f"{nome}: número inválido") from None


def _f(v) -> float | None:
    return None if v is None else float(v)


def eur(v, casas: int = 2) -> str:
    if v is None or v == "":
        return "—"
    s = f"{float(v):,.{casas}f}".replace(",", " ").replace(".", ",")
    return s + " €"


def _json(v, padrao):
    try:
        return json.loads(v) if v else padrao
    except (TypeError, ValueError):
        return padrao


def _user_ok(u: str | None) -> str | None:
    u = (u or "").strip()
    return u if u and USER_RE.match(u) else None


def _hist(t, por: str, texto: str, contrato_id=None, renovacao_id=None) -> None:
    t.insert("ct_historico", {"contrato_id": contrato_id, "renovacao_id": renovacao_id, "quando": store.now(),
                              "por": por, "texto": texto[:4000]})


# ============================================================================ valores iniciais
def garantir_padrao() -> None:
    if store.get_setting("contratos_iniciais") == "1":
        _garantir_ad_tecnico()
        return
    with store.tx() as t:
        if not t.one("SELECT id FROM ct_parametros"):
            for ch, nome, v, un, base, desde, notas in PARAMETROS_PADRAO:
                t.insert("ct_parametros", {"chave": ch, "nome": nome, "valor": v, "unidade": un, "base_legal": base,
                                           "vigente_desde": desde or None, "notas": notas, "atualizado_em": store.now(),
                                           "atualizado_por": "portal"})
            for ch, a, n, base, desde in HISTORICO_PADRAO:
                t.insert("ct_param_hist", {"chave": ch, "valor_antigo": a, "valor_novo": n, "base_legal": base,
                                           "vigente_desde": desde or None, "quando": store.now(), "por": "portal"})
        if not t.one("SELECT id FROM ct_procedimentos"):
            for ch, nome, base, lim, conv, sug, ordem in PROCEDIMENTOS_PADRAO:
                t.insert("ct_procedimentos", {"chave": ch, "nome": nome, "base_legal": base, "limite_param": lim,
                                              "min_convidados": conv, "sugerir": sug, "ordem": ordem, "ativo": 1})
        if not t.one("SELECT id FROM ct_fluxos"):
            for nome, desc, padrao, passos in FLUXOS_PADRAO:
                t.insert("ct_fluxos", {"nome": nome, "descricao": desc, "padrao": padrao, "ativo": 1,
                                       "definicao": json.dumps({"passos": passos}, ensure_ascii=False),
                                       "atualizado_em": store.now(), "atualizado_por": "portal"})
        if not t.one("SELECT id FROM ct_links"):
            for i, (tit, url, cat, desc) in enumerate(LINKS_PADRAO):
                t.insert("ct_links", {"titulo": tit, "url": url, "categoria": cat, "descricao": desc, "ordem": i + 1})
        if not t.one("SELECT id FROM ct_novidades"):
            t.insert("ct_novidades", {"titulo": "DL 177/2026: novos limiares do CCP a partir de 1 de outubro de 2026",
                                      "publicado": "2026-09-04", "criado_em": store.now(), "criado_por": "portal",
                                      "resumo": "Bens e serviços: ajuste direto abaixo de 75 000 € (antes 20 000 €) e "
                                                "consulta prévia abaixo de 130 000 € (antes 75 000 €). Empreitadas: "
                                                "150 000 € e 1 000 000 €. Os parâmetros do módulo já usam estes valores."})
    store.save_settings({"contratos_iniciais": "1"})
    _garantir_ad_tecnico()


def _garantir_ad_tecnico() -> None:
    """Instalacoes anteriores: acrescenta o procedimento "ad_tecnico" e o passo da exclusividade ao fluxo padrao
    (uma vez; se o utilizador os apagar depois, nao voltam)."""
    if store.get_setting("contratos_ad_tecnico") == "1":
        return
    with store.tx() as t:
        if not t.one("SELECT id FROM ct_procedimentos WHERE chave = ?", ("ad_tecnico",)):
            ch, nome, base, lim, conv, sug, ordem = next(p for p in PROCEDIMENTOS_PADRAO if p[0] == "ad_tecnico")
            t.insert("ct_procedimentos", {"chave": ch, "nome": nome, "base_legal": base, "limite_param": lim,
                                          "min_convidados": conv, "sugerir": sug, "ordem": ordem, "ativo": 1})
        f = t.one("SELECT id, definicao FROM ct_fluxos WHERE padrao = 1 ORDER BY id")
        if f:
            d = _json(f["definicao"], {})
            passos = d.get("passos") or []
            if passos and not any(x.get("chave") == "exclusividade" for x in passos):
                i = next((n for n, x in enumerate(passos) if x.get("chave") == "inicio"), len(passos))
                passos.insert(i, {"chave": "exclusividade", **PASSO_EXCLUSIVIDADE})
                t.run("UPDATE ct_fluxos SET definicao = ? WHERE id = ?",
                      (json.dumps({**d, "passos": passos}, ensure_ascii=False), f["id"]))
    store.save_settings({"contratos_ad_tecnico": "1"})


# ============================================================================ parametros (regras de negocio)
def parametros() -> list[dict]:
    garantir_padrao()
    with store.tx() as t:
        return t.all("SELECT * FROM ct_parametros ORDER BY id")


def params() -> dict:
    """chave -> valor numerico (ou texto)."""
    out = {}
    for p in parametros():
        try:
            out[p["chave"]] = float(p["valor"])
        except (TypeError, ValueError):
            out[p["chave"]] = p["valor"]
    return out


def historico_parametros(limite: int = 200) -> list[dict]:
    with store.tx() as t:
        return t.all("SELECT * FROM ct_param_hist ORDER BY id DESC LIMIT ?", (limite,))


def guardar_parametro(f, por: str, pid: int | None = None) -> int:
    chave = str(f.get("chave") or "").strip().lower()
    nome = str(f.get("nome") or "").strip()[:200]
    valor = str(f.get("valor") or "").strip()[:60]
    if not pid and not CHAVE_RE.match(chave):
        raise ErroContratos("Chave inválida: letras minúsculas, números e _ (ex. limiar_jurista).")
    if not nome:
        raise ErroContratos("Indique a descrição do parâmetro.")
    if valor:
        valor = str(_num(valor, "Valor")).removesuffix(".0")
    desde = str(f.get("vigente_desde") or "").strip()
    if desde and not DATA_RE.match(desde):
        raise ErroContratos("Data de início de vigência inválida.")
    d = {"nome": nome, "valor": valor, "unidade": str(f.get("unidade") or "").strip()[:10],
         "base_legal": str(f.get("base_legal") or "").strip()[:300], "vigente_desde": desde or None,
         "notas": str(f.get("notas") or "").strip()[:2000], "atualizado_em": store.now(), "atualizado_por": por}
    with store.tx() as t:
        if pid:
            antigo = t.one("SELECT * FROM ct_parametros WHERE id = ?", (pid,))
            if not antigo:
                raise ErroContratos("Parâmetro inexistente.")
            t.update("ct_parametros", pid, d)
            if (antigo["valor"] or "") != valor:
                t.insert("ct_param_hist", {"chave": antigo["chave"], "valor_antigo": antigo["valor"], "valor_novo": valor,
                                           "base_legal": d["base_legal"], "vigente_desde": d["vigente_desde"],
                                           "quando": store.now(), "por": por})
            return pid
        if t.one("SELECT id FROM ct_parametros WHERE chave = ?", (chave,)):
            raise ErroContratos("Já existe um parâmetro com essa chave.")
        nid = t.insert("ct_parametros", {"chave": chave, **d})
        t.insert("ct_param_hist", {"chave": chave, "valor_antigo": None, "valor_novo": valor, "base_legal": d["base_legal"],
                                   "vigente_desde": d["vigente_desde"], "quando": store.now(), "por": por})
        return nid


def apagar_parametro(pid: int) -> None:
    with store.tx() as t:
        p = t.one("SELECT chave FROM ct_parametros WHERE id = ?", (pid,))
        if not p:
            return
        usado = [f["nome"] for f in t.all("SELECT nome, definicao FROM ct_fluxos")
                 if f'"param": "{p["chave"]}"' in (f["definicao"] or "")]
        usado += [x["nome"] for x in t.all("SELECT nome FROM ct_procedimentos WHERE limite_param = ?", (p["chave"],))]
        if usado or p["chave"] in ("iva_taxa", "iva_casas"):
            raise ErroContratos("Parâmetro em uso" + (f" ({', '.join(usado)})" if usado else "") + ": não pode ser apagado.")
        t.run("DELETE FROM ct_parametros WHERE id = ?", (pid,))


# ============================================================================ procedimentos
def procedimentos(so_ativos: bool = False) -> list[dict]:
    garantir_padrao()
    with store.tx() as t:
        ps = t.all("SELECT * FROM ct_procedimentos ORDER BY ordem, id")
    return [p for p in ps if p["ativo"] or not so_ativos]


def nome_procedimento(chave: str | None) -> str:
    return next((p["nome"] for p in procedimentos() if p["chave"] == chave), chave or "—")


def guardar_procedimento(f, pid: int | None = None) -> int:
    chave = str(f.get("chave") or "").strip().lower()
    nome = str(f.get("nome") or "").strip()[:150]
    if not pid and not CHAVE_RE.match(chave):
        raise ErroContratos("Chave inválida (letras minúsculas, números e _).")
    if not nome:
        raise ErroContratos("Indique o nome do procedimento.")
    d = {"nome": nome, "base_legal": str(f.get("base_legal") or "").strip()[:300],
         "limite_param": str(f.get("limite_param") or "").strip()[:40],
         "min_convidados": max(0, min(99, int(f.get("min_convidados") or 0))),
         "sugerir": 1 if f.get("sugerir") else 0, "ordem": int(f.get("ordem") or 0), "ativo": 1 if f.get("ativo") else 0}
    if d["limite_param"] and d["limite_param"] not in params():
        raise ErroContratos("O limite tem de ser um parâmetro existente.")
    with store.tx() as t:
        if pid:
            t.update("ct_procedimentos", pid, d)
            return pid
        if t.one("SELECT id FROM ct_procedimentos WHERE chave = ?", (chave,)):
            raise ErroContratos("Já existe um procedimento com essa chave.")
        return t.insert("ct_procedimentos", {"chave": chave, **d})


def sugerir_procedimento(valor: float | None, objeto: str | None = None) -> dict | None:
    """O procedimento de menor exigencia cujo limite (parametro) admite o valor sem IVA. Empreitadas usam os seus limiares."""
    if valor is None:
        return None
    p = params()
    ps = [x for x in procedimentos(True) if x["sugerir"]]
    for x in ps:
        lim_ch = x["limite_param"]
        if objeto == "empreitada":
            lim_ch = {"ajuste_direto": "limiar_ad_empreitada", "consulta_previa": "limiar_cp_empreitada"}.get(x["chave"], lim_ch)
        if not lim_ch:
            return {**x, "motivo": "sem limite de valor"}
        lim = p.get(lim_ch)
        if not isinstance(lim, float):
            continue
        if valor <= lim if lim_ch in INCLUSIVOS else valor < lim:
            return {**x, "motivo": f"{eur(valor)} {'≤' if lim_ch in INCLUSIVOS else '<'} {eur(lim, 0)} ({lim_ch})"}
    return None


def iva(valor: float | None, ambito: str) -> dict:
    """Taxa, IVA e total. Europeu e extracomunitario: sem IVA (autoliquidacao pelo adquirente)."""
    p = params()
    if valor is None:
        return {"taxa": None, "iva": None, "total": None}
    taxa = 0.0 if ambito in ("europeu", "extra") else float(p.get("iva_taxa") or 0)
    casas = int(p.get("iva_casas") if isinstance(p.get("iva_casas"), float) else 2)
    total = round(valor * (1 + taxa / 100), casas)
    return {"taxa": taxa, "iva": round(total - valor, 2), "total": total}


# ============================================================================ fluxos
def fluxos(so_ativos: bool = False) -> list[dict]:
    garantir_padrao()
    with store.tx() as t:
        fs = t.all("SELECT * FROM ct_fluxos ORDER BY padrao DESC, nome")
        uso = {r["fluxo_id"]: r["n"] for r in t.all(
            "SELECT fluxo_id, COUNT(*) AS n FROM ct_renovacoes GROUP BY fluxo_id")}
    for f in fs:
        f["passos"] = _json(f["definicao"], {}).get("passos", [])
        f["uso"] = uso.get(f["id"]) or 0
    return [f for f in fs if f["ativo"] or not so_ativos]


def fluxo(fid: int | None) -> dict | None:
    if not fid:
        return None
    return next((f for f in fluxos() if f["id"] == fid), None)


def fluxo_padrao() -> dict | None:
    fs = fluxos(True)
    return next((f for f in fs if f["padrao"]), fs[0] if fs else None)


def _limpar_cond(c) -> dict | None:
    if not isinstance(c, dict):
        return None
    regras = []
    for r in c.get("regras") or []:
        if not isinstance(r, dict) or r.get("campo") not in CAMPOS or r.get("op") not in OPERADORES:
            continue
        regras.append({"campo": r["campo"], "op": r["op"], "valor": str(r.get("valor") or "")[:200],
                       "param": str(r.get("param") or "")[:40]})
    if not regras:
        return None
    return {"modo": "qualquer" if c.get("modo") == "qualquer" else "todas", "regras": regras}


def guardar_fluxo(dados: dict, por: str, fid: int | None = None) -> int:
    nome = str(dados.get("nome") or "").strip()[:150]
    if not nome:
        raise ErroContratos("Indique o nome do fluxo.")
    passos, vistos = [], set()
    for i, p in enumerate(dados.get("passos") or []):
        if not isinstance(p, dict) or not str(p.get("nome") or "").strip():
            continue
        ch = re.sub(r"[^a-z0-9_]", "_", str(p.get("chave") or "").strip().lower())[:40] or f"passo{i + 1}"
        while ch in vistos:
            ch += "_"
        vistos.add(ch)
        try:
            prazo = max(0, min(999, int(p.get("prazo_dias") or 0))) or None
        except (TypeError, ValueError):
            prazo = None
        passos.append({"chave": ch, "nome": str(p["nome"]).strip()[:200], "descricao": str(p.get("descricao") or "")[:2000],
                       "base_legal": str(p.get("base_legal") or "")[:300], "prazo_dias": prazo, "npd": bool(p.get("npd")),
                       "cond": _limpar_cond(p.get("cond"))})
    if not passos:
        raise ErroContratos("O fluxo precisa de pelo menos um passo.")
    pr = params()
    for p in passos:
        for r in (p["cond"] or {}).get("regras", []):
            if r["param"] and r["param"] not in pr:
                raise ErroContratos(f"Passo \"{p['nome']}\": parâmetro {r['param']} não existe.")
    d = {"nome": nome, "descricao": str(dados.get("descricao") or "").strip()[:500],
         "definicao": json.dumps({"passos": passos}, ensure_ascii=False), "ativo": 1 if dados.get("ativo", True) else 0,
         "atualizado_em": store.now(), "atualizado_por": por}
    with store.tx() as t:
        if dados.get("padrao"):
            t.run("UPDATE ct_fluxos SET padrao = 0")
            d["padrao"] = 1
        if fid:
            t.update("ct_fluxos", fid, d)
            return fid
        return t.insert("ct_fluxos", d)


def duplicar_fluxo(fid: int, por: str) -> int:
    f = fluxo(fid)
    if not f:
        raise ErroContratos("Fluxo inexistente.")
    return guardar_fluxo({"nome": f"{f['nome']} (cópia)"[:150], "descricao": f["descricao"], "passos": f["passos"]}, por)


def apagar_fluxo(fid: int) -> None:
    with store.tx() as t:
        if t.one("SELECT id FROM ct_renovacoes WHERE fluxo_id = ?", (fid,)) or \
           t.one("SELECT id FROM ct_contratos WHERE fluxo_id = ?", (fid,)):
            raise ErroContratos("Fluxo em uso por contratos ou renovações: desative-o em vez de apagar.")
        t.run("DELETE FROM ct_fluxos WHERE id = ?", (fid,))


# ---------------------------------------------------------------------------- avaliar condicoes
def _txt_regra(r: dict, p: dict) -> str:
    campo = CAMPOS.get(r["campo"], (r["campo"],))[0]
    if r.get("param"):
        v = p.get(r["param"])
        alvo = f"{r['param']} ({eur(v, 0) if isinstance(v, float) and r['campo'] == 'valor_sem_iva' else v})"
    else:
        alvo = r.get("valor") or "—"
    return f"{campo} {OPERADORES.get(r['op'], r['op'])} {alvo}"


def _regra(r: dict, ctx: dict, p: dict) -> bool | None:
    """True/False; None se faltar o valor (ex. renovacao ainda sem valor)."""
    v = ctx.get(r["campo"])
    alvo = p.get(r["param"]) if r.get("param") else r.get("valor")
    if v is None or v == "":
        return None
    if r["op"] in ("em", "fora"):
        lista = [x.strip() for x in str(alvo or "").split(",") if x.strip()]
        res = str(v) in lista
        return res if r["op"] == "em" else not res
    if CAMPOS.get(r["campo"], ("", "txt"))[1] == "num":
        try:
            a, b = float(v), float(alvo)
        except (TypeError, ValueError):
            return None
    else:
        a, b = str(v), str(alvo or "")
        if r["op"] not in ("==", "!="):
            return None
    return {">=": a >= b, ">": a > b, "<": a < b, "<=": a <= b, "==": a == b, "!=": a != b}[r["op"]]


def avaliar(cond: dict | None, ctx: dict, p: dict | None = None) -> tuple[bool, str]:
    """(aplicavel, motivo). Sem condicoes: aplica-se sempre. Valor em falta: aplica-se (por precaucao)."""
    if not cond or not cond.get("regras"):
        return True, ""
    p = params() if p is None else p
    res = [(_regra(r, ctx, p), _txt_regra(r, p)) for r in cond["regras"]]
    if any(v is None for v, _ in res):
        falta = "; ".join(t for v, t in res if v is None)
        return True, f"A confirmar (falta o valor): {falta}"
    if cond.get("modo") == "qualquer":
        ok = [t for v, t in res if v]
        return (True, "Porque " + " ou ".join(ok)) if ok else (False, "Não se verifica: " + " ou ".join(t for _, t in res))
    nok = [t for v, t in res if not v]
    return (False, "Não se verifica: " + "; ".join(nok)) if nok else (True, "Porque " + " e ".join(t for _, t in res))


def simular(fid: int, ctx: dict) -> list[dict]:
    f = fluxo(fid)
    if not f:
        raise ErroContratos("Fluxo inexistente.")
    p = params()
    out = []
    for x in f["passos"]:
        ok, motivo = avaliar(x.get("cond"), ctx, p)
        out.append({"chave": x["chave"], "nome": x["nome"], "aplicavel": ok, "motivo": motivo})
    return out


# ============================================================================ pessoas e organizacao
def pessoas() -> dict:
    from . import equipa
    return equipa.pessoas()


def nome_pessoa(u: str | None, ps: dict | None = None) -> str:
    if not u:
        return ""
    ps = pessoas() if ps is None else ps
    return (ps.get(u) or {}).get("nome") or u


def unidades() -> list[dict]:
    with store.tx() as t:
        us = t.all("SELECT * FROM ct_unidades ORDER BY ordem, nome")
        eqs = {e["id"]: e for e in t.all("SELECT id, nome FROM eq_equipas")}
        ms = t.all("SELECT equipa_id, username FROM eq_membros")
        nc = {r["unidade_id"]: r["n"] for r in t.all(
            "SELECT unidade_id, COUNT(*) AS n FROM ct_contratos WHERE estado = 'ativo' GROUP BY unidade_id")}
    por_eq = {}
    for m in ms:
        por_eq.setdefault(m["equipa_id"], []).append(m["username"])
    por_id = {u["id"]: u for u in us}
    for u in us:
        u["membros"] = _json(u["membros"], [])
        u["equipa"] = (eqs.get(u["equipa_id"]) or {}).get("nome")
        u["equipa_membros"] = por_eq.get(u["equipa_id"], [])
        u["n_contratos"] = nc.get(u["id"]) or 0
        caminho, x, n = [], u, 0
        while x and n < 20:
            caminho.insert(0, x["sigla"] or x["nome"])
            x, n = por_id.get(x["pai_id"]), n + 1
        u["caminho"] = " › ".join(caminho)
    return us


def arvore(us: list[dict] | None = None) -> list[dict]:
    us = unidades() if us is None else us
    filhos = {}
    for u in us:
        filhos.setdefault(u["pai_id"] if any(x["id"] == u["pai_id"] for x in us) else None, []).append(u)

    def ramo(pid, n=0):
        return [{**u, "filhos": ramo(u["id"], n + 1) if n < 15 else []} for u in filhos.get(pid, [])]
    return ramo(None)


def descendentes(uid: int, us: list[dict] | None = None) -> set:
    us = unidades() if us is None else us
    out, novo = {uid}, {uid}
    while novo:
        novo = {u["id"] for u in us if u["pai_id"] in novo and u["id"] not in out}
        out |= novo
    return out


def guardar_unidade(f, membros: list[str], uid: int | None = None) -> int:
    nome = str(f.get("nome") or "").strip()[:150]
    if not nome:
        raise ErroContratos("Indique o nome.")
    tipo = f.get("tipo") if f.get("tipo") in TIPOS_UNIDADE else "seccao"
    pai = int(f.get("pai_id") or 0) or None
    us = unidades()
    if pai and (not any(u["id"] == pai for u in us) or (uid and pai in descendentes(uid, us))):
        raise ErroContratos("Unidade superior inválida (não pode ser ela própria nem uma das suas subunidades).")
    cor = str(f.get("cor") or "").strip()
    d = {"nome": nome, "sigla": str(f.get("sigla") or "").strip()[:30], "tipo": tipo, "pai_id": pai,
         "equipa_id": int(f.get("equipa_id") or 0) or None, "cor": cor if COR_RE.match(cor) else None,
         "membros": json.dumps(sorted({m for m in (_user_ok(x) for x in membros) if m})),
         "ordem": int(f.get("ordem") or 0)}
    with store.tx() as t:
        if uid:
            t.update("ct_unidades", uid, d)
            return uid
        return t.insert("ct_unidades", d)


def apagar_unidade(uid: int) -> None:
    with store.tx() as t:
        if t.one("SELECT id FROM ct_unidades WHERE pai_id = ?", (uid,)):
            raise ErroContratos("Tem subunidades: apague-as ou mude-as de unidade primeiro.")
        if t.one("SELECT id FROM ct_contratos WHERE unidade_id = ?", (uid,)):
            raise ErroContratos("Tem contratos: passe-os para outra unidade primeiro.")
        t.run("DELETE FROM ct_unidades WHERE id = ?", (uid,))


# ============================================================================ permissoes
def ve_tudo(user) -> bool:
    return user.total or user.can("contratos.admin")


def unidades_do(user, us: list[dict] | None = None) -> set:
    """Unidades onde o utilizador esta (diretamente ou pela equipa) e todas as que dependem delas."""
    us = unidades() if us is None else us
    base = {u["id"] for u in us if user.username in u["membros"] or user.username in u["equipa_membros"]}
    out = set()
    for b in base:
        out |= descendentes(b, us)
    return out


def pode_ver(user, c: dict, minhas: set | None = None) -> bool:
    if ve_tudo(user) or user.username in (c.get("responsavel"), c.get("gestor"), c.get("criado_por")):
        return True
    return c.get("unidade_id") in (unidades_do(user) if minhas is None else minhas)


def pode_editar(user, c: dict | None) -> bool:
    if ve_tudo(user):
        return True
    if not user.can("contratos.gerir"):
        return False
    return c is None or pode_ver(user, c)


# ============================================================================ entidades (empresas e parceiros)
def _entidade_txt(empresa: str | None, parceiro: str | None) -> str | None:
    """Nome a mostrar nas listas e avisos: a empresa; sem empresa, o parceiro."""
    return empresa or (f"{parceiro} (parceiro)" if parceiro else None)


def entidades(tipo: str | None = None) -> list[dict]:
    with store.tx() as t:
        es = t.all("SELECT * FROM ct_entidades ORDER BY nome")
        uso = {}
        for r in t.all("SELECT empresa_id, parceiro_id FROM ct_contratos"):
            for k in (r["empresa_id"], r["parceiro_id"]):
                if k:
                    uso[k] = uso.get(k, 0) + 1
    for e in es:
        e["contactos"] = _json(e["contactos"], [])
        e["n_contratos"] = uso.get(e["id"], 0)
    if tipo == "empresa":
        es = [e for e in es if e["tipo"] in ("empresa", "ambos")]
    elif tipo == "parceiro":
        es = [e for e in es if e["tipo"] in ("parceiro", "ambos")]
    return es


def entidade(eid: int | None) -> dict | None:
    return next((e for e in entidades() if e["id"] == eid), None) if eid else None


def guardar_entidade(f, contactos: list[dict], por: str, eid: int | None = None) -> int:
    nome = str(f.get("nome") or "").strip()[:200]
    if not nome:
        raise ErroContratos("Indique o nome da empresa / parceiro.")
    nif = re.sub(r"\s", "", str(f.get("nif") or ""))[:20]
    if nif and not re.match(r"^[A-Z]{0,2}\d{6,15}$", nif.upper()):
        raise ErroContratos("NIF inválido (só números, com o prefixo do país se for estrangeiro, ex. ES12345678).")
    cs = []
    for c in contactos:
        c = {k: str(c.get(k) or "").strip()[:200] for k in ("nome", "funcao", "telefone", "email")}
        if any(c.values()):
            cs.append(c)
    d = {"nome": nome, "tipo": f.get("tipo") if f.get("tipo") in TIPOS_ENTIDADE else "empresa", "nif": nif.upper(),
         "codigo_sig": str(f.get("codigo_sig") or "").strip()[:40], "morada": str(f.get("morada") or "").strip()[:300],
         "telefone": str(f.get("telefone") or "").strip()[:40], "email": str(f.get("email") or "").strip()[:255],
         "website": str(f.get("website") or "").strip()[:255], "notas": str(f.get("notas") or "").strip()[:4000],
         "contactos": json.dumps(cs, ensure_ascii=False)}
    with store.tx() as t:
        if nif and t.one("SELECT id FROM ct_entidades WHERE nif = ? AND id <> ?", (d["nif"], eid or 0)):
            raise ErroContratos("Já existe uma empresa/parceiro com esse NIF.")
        if eid:
            t.update("ct_entidades", eid, d)
            return eid
        return t.insert("ct_entidades", {**d, "criado_em": store.now(), "criado_por": por})


def apagar_entidade(eid: int) -> None:
    with store.tx() as t:
        if t.one("SELECT id FROM ct_contratos WHERE empresa_id = ? OR parceiro_id = ?", (eid, eid)) or \
           t.one("SELECT id FROM ct_renovacoes WHERE parceiro_id = ?", (eid,)):
            raise ErroContratos("Em uso em contratos ou renovações.")
        t.run("DELETE FROM ct_entidades WHERE id = ?", (eid,))


# ============================================================================ contratos
def _periodo(c: dict, ano: int) -> tuple[str, str]:
    """Datas de uma renovacao a partir das de referencia do contrato (MM-DD) e da validade."""
    ini_ref = c.get("ref_inicio") or "01-01"
    m, d = int(ini_ref[:2]), int(ini_ref[3:])
    try:
        ini = dt.date(ano, m, d)
    except ValueError:
        ini = dt.date(ano, m, 28)
    meses = int(c.get("validade_meses") or 12)
    y, mm = divmod(ini.month - 1 + meses, 12)
    try:
        fim = dt.date(ini.year + y, mm + 1, ini.day) - dt.timedelta(days=1)
    except ValueError:
        fim = dt.date(ini.year + y, mm + 1, 28)
    if c.get("ref_fim") and meses == 12:       # data de fim indicada (ex. 31-12)
        fm, fd = int(c["ref_fim"][:2]), int(c["ref_fim"][3:])
        try:
            f2 = dt.date(ano if (fm, fd) >= (m, d) else ano + 1, fm, fd)
            fim = f2
        except ValueError:
            pass
    return ini.isoformat(), fim.isoformat()


def _enriquecer_contratos(cs: list[dict]) -> list[dict]:
    if not cs:
        return cs
    es = {e["id"]: e for e in entidades()}
    us = {u["id"]: u for u in unidades()}
    ps = pessoas()
    fs = {f["id"]: f["nome"] for f in fluxos()}
    ids = [c["id"] for c in cs]
    marca = ",".join("?" * len(ids))
    with store.tx() as t:
        rs = t.all(f"SELECT * FROM ct_renovacoes WHERE contrato_id IN ({marca}) ORDER BY ano, id", ids)
    por_c = {}
    for r in rs:
        _num_renov(r)
        por_c.setdefault(r["contrato_id"], []).append(r)
    h = hoje().isoformat()
    for c in cs:
        c["empresa"] = (es.get(c["empresa_id"]) or {}).get("nome")
        c["parceiro"] = (es.get(c["parceiro_id"]) or {}).get("nome")
        c["entidade"] = _entidade_txt(c["empresa"], c["parceiro"])
        c["unidade"] = (us.get(c["unidade_id"]) or {}).get("caminho")
        c["responsavel_nome"] = nome_pessoa(c["responsavel"], ps)
        c["gestor_nome"] = nome_pessoa(c["gestor"], ps)
        c["fluxo"] = fs.get(c["fluxo_id"])
        c["validade_txt"] = VALIDADES.get(c["validade_meses"]) or f"{c['validade_meses']} meses"
        c["ambito_txt"] = AMBITOS.get(c["ambito"], c["ambito"])
        c["renovacoes"] = rs_c = por_c.get(c["id"], [])
        atuais = [r for r in rs_c if r["estado"] != "cancelada"]
        c["atual"] = next((r for r in atuais if (r["data_inicio"] or "") <= h <= (r["data_fim"] or "")), None)
        c["ultima"] = atuais[-1] if atuais else None
        c["seguinte"] = next((r for r in atuais if (r["data_inicio"] or "") > h), None)
        c["em_curso"] = next((r for r in atuais if r["estado"] in ("por_iniciar", "em_curso")), None)
        fim = (c["atual"] or c["ultima"] or {}).get("data_fim")
        c["fim"] = fim
        c["dias"] = (dt.date.fromisoformat(fim) - hoje()).days if fim else None
    return cs


def contratos(user, filtros: dict | None = None) -> list[dict]:
    f = filtros or {}
    with store.tx() as t:
        cs = t.all("SELECT * FROM ct_contratos ORDER BY titulo")
    us = unidades()
    minhas = unidades_do(user, us)
    cs = [c for c in cs if pode_ver(user, c, minhas)]
    if f.get("unidade"):
        sub = descendentes(int(f["unidade"]), us)
        cs = [c for c in cs if c["unidade_id"] in sub]
    if f.get("estado"):
        cs = [c for c in cs if c["estado"] == f["estado"]]
    if f.get("empresa"):
        cs = [c for c in cs if f["empresa"] in (c["empresa_id"], c["parceiro_id"])]
    cs = _enriquecer_contratos(cs)
    if f.get("q"):
        q = f["q"].lower()
        cs = [c for c in cs if q in " ".join(str(x or "") for x in (c["titulo"], c["descricao"], c["empresa"], c["parceiro"])).lower()
              or any(q in (r["npd"] or "").lower() for r in c["renovacoes"])]
    return cs


def contrato(cid: int) -> dict | None:
    with store.tx() as t:
        c = t.one("SELECT * FROM ct_contratos WHERE id = ?", (cid,))
        if not c:
            return None
        hist = t.all("SELECT * FROM ct_historico WHERE contrato_id = ? ORDER BY id DESC LIMIT 200", (cid,))
    c = _enriquecer_contratos([c])[0]
    c["historico"] = hist
    return c


def guardar_contrato(f, user, cid: int | None = None) -> int:
    titulo = str(f.get("titulo") or "").strip()[:200]
    if not titulo:
        raise ErroContratos("Indique o título do contrato.")
    try:
        meses = int(f.get("validade_meses") or 0) or int(f.get("validade_outra") or 0)
    except ValueError:
        meses = 0
    if not 1 <= meses <= 240:
        raise ErroContratos("Validade inválida (1 a 240 meses).")
    refs = {}
    for k in ("ref_inicio", "ref_fim"):
        v = str(f.get(k) or "").strip()
        if re.match(r"^\d{1,2}/\d{1,2}$", v):          # 1/1 -> 01-01 (dia/mes)
            d_, m_ = v.split("/")
            v = f"{int(m_):02d}-{int(d_):02d}"
        if v and not MMDD_RE.match(v):
            raise ErroContratos("Datas de referência no formato dia/mês (ex. 1/1 e 31/12).")
        refs[k] = v or None
    ids = {}
    for k in ("empresa_id", "parceiro_id", "unidade_id", "fluxo_id"):
        try:
            ids[k] = int(f.get(k) or 0) or None
        except ValueError:
            ids[k] = None
    if ids["empresa_id"] and not entidade(ids["empresa_id"]):
        raise ErroContratos("Empresa inválida.")
    if ids["parceiro_id"] and not entidade(ids["parceiro_id"]):
        raise ErroContratos("Parceiro inválido.")
    d = {"titulo": titulo, "descricao": str(f.get("descricao") or "").strip()[:8000],
         "objeto": f.get("objeto") if f.get("objeto") in OBJETOS else "servicos", **ids,
         "responsavel": _user_ok(f.get("responsavel")), "gestor": _user_ok(f.get("gestor")), "validade_meses": meses,
         **refs, "ambito": f.get("ambito") if f.get("ambito") in AMBITOS else "nacional",
         "pagamento": f.get("pagamento") if f.get("pagamento") in PAGAMENTOS else "anual",
         "procedimento": str(f.get("procedimento") or "")[:30] or None,
         "centro_custo": str(f.get("centro_custo") or "").strip()[:60] or None,
         "estado": "terminado" if f.get("estado") == "terminado" else "ativo",
         "notas": str(f.get("notas") or "").strip()[:8000], "atualizado_em": store.now()}
    antigo = contrato(cid) if cid else None
    if cid and not antigo:
        raise ErroContratos("Contrato inexistente.")
    if not pode_editar(user, antigo) or (d["unidade_id"] and not ve_tudo(user)
                                          and d["unidade_id"] not in unidades_do(user) and not antigo):
        raise ErroContratos("Sem permissão para este contrato / unidade.")
    with store.tx() as t:
        if cid:
            mud = [k for k in d if k != "atualizado_em" and str(antigo.get(k) or "") != str(d[k] or "")]
            t.update("ct_contratos", cid, d)
            if mud:
                _hist(t, user.username, "Contrato alterado: " + ", ".join(mud), contrato_id=cid)
            return cid
        nid = t.insert("ct_contratos", {**d, "criado_em": store.now(), "criado_por": user.username})
        _hist(t, user.username, "Contrato criado", contrato_id=nid)
        return nid


def apagar_contrato(cid: int) -> None:
    with store.tx() as t:
        rids = [r["id"] for r in t.all("SELECT id FROM ct_renovacoes WHERE contrato_id = ?", (cid,))]
        for rid in rids:
            t.run("DELETE FROM ct_passos WHERE renovacao_id = ?", (rid,))
        t.run("DELETE FROM ct_renovacoes WHERE contrato_id = ?", (cid,))
        t.run("DELETE FROM ct_historico WHERE contrato_id = ?", (cid,))
        t.run("DELETE FROM ct_alertas WHERE contrato_id = ?", (cid,))
        t.run("DELETE FROM ct_fichas WHERE contrato_id = ?", (cid,))
        t.run("UPDATE lic_licencas SET contrato_id = NULL WHERE contrato_id = ?", (cid,))   # modulo Licencas
        t.run("DELETE FROM ct_contratos WHERE id = ?", (cid,))


# ============================================================================ renovacoes
def _num_renov(r: dict) -> dict:
    for k in ("valor_sem_iva", "taxa_iva", "valor_iva", "valor_com_iva"):
        r[k] = _f(r.get(k))
    enc = r.get("encargos")
    r["encargos"] = enc if isinstance(enc, list) else _json(enc, [])
    r["estado_txt"] = ESTADOS_RENOV.get(r["estado"], r["estado"])
    return r


def _ctx(c: dict, r: dict) -> dict:
    meses = None
    if r.get("data_inicio") and r.get("data_fim"):
        a, b = dt.date.fromisoformat(r["data_inicio"]), dt.date.fromisoformat(r["data_fim"])
        meses = round(((b - a).days + 1) / 30.44)
    return {"valor_sem_iva": r.get("valor_sem_iva"), "duracao_meses": meses or c.get("validade_meses"),
            "procedimento": r.get("procedimento") or c.get("procedimento"), "ambito": c.get("ambito"),
            "objeto": c.get("objeto"), "pagamento": c.get("pagamento"),
            "tem_parceiro": 1 if (r.get("parceiro_id") or c.get("parceiro_id")) else 0}


def renovacao(rid: int) -> dict | None:
    with store.tx() as t:
        r = t.one("SELECT * FROM ct_renovacoes WHERE id = ?", (rid,))
        if not r:
            return None
        r["passos"] = t.all("SELECT * FROM ct_passos WHERE renovacao_id = ? ORDER BY ordem, id", (rid,))
        r["historico"] = t.all("SELECT * FROM ct_historico WHERE renovacao_id = ? ORDER BY id DESC LIMIT 200", (rid,))
    _num_renov(r)
    ps = pessoas()
    h = hoje().isoformat()
    for p in r["passos"]:
        p["cond"] = _json(p["condicao"], None)
        p["atrasado"] = bool(p["aplicavel"] and p["estado"] in ("pendente", "em_curso") and p["prazo"] and p["prazo"] < h)
        p["feito_por_nome"] = nome_pessoa(p["feito_por"], ps)
    aplic = [p for p in r["passos"] if p["aplicavel"] and p["estado"] != "dispensado"]
    r["n_passos"] = len(aplic)
    r["n_feitos"] = sum(1 for p in aplic if p["estado"] == "feito")
    r["progresso"] = round(100 * r["n_feitos"] / r["n_passos"]) if r["n_passos"] else 0
    r["passo_atual"] = next((p for p in aplic if p["estado"] != "feito"), None)
    r["parceiro"] = (entidade(r["parceiro_id"]) or {}).get("nome")
    r["procedimento_txt"] = nome_procedimento(r["procedimento"])
    r["fluxo"] = (fluxo(r["fluxo_id"]) or {}).get("nome")
    return r


def _instanciar(t, rid: int, fl: dict, c: dict, r: dict) -> None:
    p = params()
    ctx = _ctx(c, r)
    for i, x in enumerate(fl["passos"]):
        ok, motivo = avaliar(x.get("cond"), ctx, p)
        t.insert("ct_passos", {"renovacao_id": rid, "ordem": (i + 1) * 10, "chave": x["chave"], "nome": x["nome"],
                               "descricao": x.get("descricao") or "", "base_legal": x.get("base_legal") or "",
                               "condicao": json.dumps(x.get("cond")) if x.get("cond") else None,
                               "aplicavel": 1 if ok else 0, "motivo": motivo[:300], "manual": 0,
                               "estado": "pendente", "prazo_dias": x.get("prazo_dias"),
                               "notas": "npd" if x.get("npd") else None})


def _reavaliar(t, rid: int, c: dict, r: dict) -> list[str]:
    """Reavalia os passos pendentes nao alterados a mao. Devolve o que mudou."""
    p = params()
    ctx = _ctx(c, r)
    mud = []
    for x in t.all("SELECT * FROM ct_passos WHERE renovacao_id = ?", (rid,)):
        if x["manual"] or x["estado"] in ("feito", "dispensado"):
            continue
        ok, motivo = avaliar(_json(x["condicao"], None), ctx, p)
        if int(bool(ok)) != x["aplicavel"] or motivo != (x["motivo"] or ""):
            t.run("UPDATE ct_passos SET aplicavel = ?, motivo = ? WHERE id = ?", (1 if ok else 0, motivo[:300], x["id"]))
            if int(bool(ok)) != x["aplicavel"]:
                mud.append(f"{x['nome']}: {'passa a aplicar-se' if ok else 'deixa de se aplicar'}")
    return mud


def _estado(t, rid: int, por: str | None = None) -> str:
    r = t.one("SELECT estado FROM ct_renovacoes WHERE id = ?", (rid,))
    if r["estado"] == "cancelada":
        return "cancelada"
    ps = [x for x in t.all("SELECT * FROM ct_passos WHERE renovacao_id = ? ORDER BY ordem, id", (rid,))
          if x["aplicavel"] and x["estado"] != "dispensado"]
    if ps and all(x["estado"] == "feito" for x in ps):
        novo = "concluida"
    elif any(x["estado"] in ("feito", "em_curso") for x in ps):
        novo = "em_curso"
    else:
        novo = "por_iniciar"
    # prazo do passo atual (a contar de agora, se ainda nao tem)
    atual = next((x for x in ps if x["estado"] != "feito"), None)
    if atual and not atual["prazo"] and atual["prazo_dias"] and novo != "por_iniciar":
        t.run("UPDATE ct_passos SET prazo = ? WHERE id = ?",
              ((hoje() + dt.timedelta(days=int(atual["prazo_dias"]))).isoformat(), atual["id"]))
    if novo != r["estado"]:
        t.run("UPDATE ct_renovacoes SET estado = ?, concluida_em = ?, atualizado_em = ? WHERE id = ?",
              (novo, store.now() if novo == "concluida" else None, store.now(), rid))
        if por:
            _hist(t, por, f"Estado: {ESTADOS_RENOV[novo]}", renovacao_id=rid)
    return novo


def renovacao_padrao(c: dict) -> dict:
    """Valores para uma nova renovacao: o ano seguinte ao da ultima (ou o atual) e os valores da ultima."""
    ult = c.get("ultima")
    if ult:
        ano = int(ult["ano"]) + max(1, int(c["validade_meses"] or 12) // 12)
    else:
        ano = hoje().year
    ini, fim = _periodo(c, ano)
    d = {"ano": ano, "data_inicio": ini, "data_fim": fim, "procedimento": c.get("procedimento"),
         "fluxo_id": c.get("fluxo_id") or (fluxo_padrao() or {}).get("id"), "parceiro_id": None, "encargos": []}
    if ult:
        d.update(valor_sem_iva=ult["valor_sem_iva"], procedimento=ult["procedimento"] or d["procedimento"])
    return d


def guardar_renovacao(f, c: dict, user, rid: int | None = None) -> int:
    if not pode_editar(user, c):
        raise ErroContratos("Sem permissão para editar este contrato.")
    try:
        ano = int(f.get("ano") or 0)
    except ValueError:
        ano = 0
    if not 2000 <= ano <= 2100:
        raise ErroContratos("Ano inválido.")
    ini, fim = str(f.get("data_inicio") or "").strip(), str(f.get("data_fim") or "").strip()
    if not ini or not fim:
        ini, fim = _periodo(c, ano)
    if not DATA_RE.match(ini) or not DATA_RE.match(fim) or fim < ini:
        raise ErroContratos("Datas inválidas (o fim tem de ser depois do início).")
    valor = _num(f.get("valor_sem_iva"), "Valor sem IVA")
    calc = iva(valor, c["ambito"])
    com = _num(f.get("valor_com_iva"), "Valor com IVA")
    if com is None:
        com = calc["total"]
    taxa = calc["taxa"]
    enc = []
    for a, v in zip(f.getlist("enc_ano") if hasattr(f, "getlist") else [], f.getlist("enc_valor") if hasattr(f, "getlist") else []):
        try:
            a = int(a)
        except (TypeError, ValueError):
            continue
        vv = _num(v, f"Encargo {a}")
        if vv is not None:
            enc.append({"ano": a, "valor": vv})
    proc = str(f.get("procedimento") or "").strip()[:30] or None
    if not proc and valor is not None:                        # sem escolha: o sugerido pelo valor
        proc = (sugerir_procedimento(valor, c.get("objeto")) or {}).get("chave")
    if proc and not any(p["chave"] == proc for p in procedimentos()):
        raise ErroContratos("Procedimento inválido.")
    fid = int(f.get("fluxo_id") or 0) or None
    if not rid and not fid:
        fid = (fluxo_padrao() or {}).get("id")
    fl = fluxo(fid)
    if fid and not fl:
        raise ErroContratos("Fluxo inválido.")
    d = {"ano": ano, "data_inicio": ini, "data_fim": fim, "parceiro_id": int(f.get("parceiro_id") or 0) or None,
         "npd": str(f.get("npd") or "").strip()[:40], "procedimento": proc, "valor_sem_iva": valor, "taxa_iva": taxa,
         "valor_iva": round(com - valor, 2) if com is not None and valor is not None else None, "valor_com_iva": com,
         "encargos": json.dumps(enc), "notas": str(f.get("notas") or "").strip()[:8000], "atualizado_em": store.now()}
    with store.tx() as t:
        if t.one("SELECT id FROM ct_renovacoes WHERE contrato_id = ? AND ano = ? AND id <> ? AND estado <> 'cancelada'",
                 (c["id"], ano, rid or 0)):
            raise ErroContratos(f"Já existe uma renovação de {ano} para este contrato.")
        if rid:
            antigo = t.one("SELECT * FROM ct_renovacoes WHERE id = ?", (rid,))
            if fid and fid != antigo["fluxo_id"]:
                # mudar de fluxo: refaz os passos ainda nao feitos
                t.run("DELETE FROM ct_passos WHERE renovacao_id = ? AND estado <> 'feito'", (rid,))
                feitos = {x["chave"] for x in t.all("SELECT chave FROM ct_passos WHERE renovacao_id = ?", (rid,))}
                _instanciar(t, rid, {"passos": [x for x in fl["passos"] if x["chave"] not in feitos]}, c, d)
                d["fluxo_id"] = fid
                _hist(t, user.username, f"Fluxo mudado para {fl['nome']}", renovacao_id=rid)
            t.update("ct_renovacoes", rid, d)
            _num_renov(antigo)
            mud = [k for k in ("valor_sem_iva", "valor_com_iva", "procedimento", "npd", "data_inicio", "data_fim")
                   if str(antigo.get(k) or "") != str(d[k] or "")]
            mud_p = _reavaliar(t, rid, c, d)
            if mud or mud_p:
                _hist(t, user.username, "Alterado: " + ", ".join(mud + mud_p), renovacao_id=rid)
        else:
            d.update(contrato_id=c["id"], fluxo_id=fid, estado="por_iniciar", criado_em=store.now(), criado_por=user.username)
            rid = t.insert("ct_renovacoes", d)
            if fl:
                _instanciar(t, rid, fl, c, d)
            _hist(t, user.username, f"Renovação {ano} criada" + (f" (fluxo {fl['nome']})" if fl else ""), renovacao_id=rid)
            _hist(t, user.username, f"Renovação {ano} criada", contrato_id=c["id"])
        _estado(t, rid, user.username)
    return rid


def passo(rid: int, pid: int, acao: str, dados: dict, user) -> None:
    with store.tx() as t:
        x = t.one("SELECT * FROM ct_passos WHERE id = ? AND renovacao_id = ?", (pid, rid))
        if not x and acao != "novo":
            raise ErroContratos("Passo inexistente.")
        notas = str(dados.get("notas") or "").strip()[:4000]
        if acao == "feito":
            t.run("UPDATE ct_passos SET estado = 'feito', feito_em = ?, feito_por = ?, aplicavel = 1 WHERE id = ?",
                  (store.now(), user.username, pid))
            _hist(t, user.username, f"✓ {x['nome']}" + (f" — {notas}" if notas else ""), renovacao_id=rid)
            if x["notas"] == "npd" or x["chave"] == "fpp":
                npd = str(dados.get("npd") or "").strip()[:40]
                if npd:
                    t.run("UPDATE ct_renovacoes SET npd = ? WHERE id = ?", (npd, rid))
                    _hist(t, user.username, f"NPD {npd}", renovacao_id=rid)
        elif acao == "em_curso":
            prazo = x["prazo"] or ((hoje() + dt.timedelta(days=int(x["prazo_dias"]))).isoformat() if x["prazo_dias"] else None)
            t.run("UPDATE ct_passos SET estado = 'em_curso', prazo = ? WHERE id = ?", (prazo, pid))
            _hist(t, user.username, f"▶ {x['nome']} em curso", renovacao_id=rid)
        elif acao == "reabrir":
            t.run("UPDATE ct_passos SET estado = 'pendente', feito_em = NULL, feito_por = NULL WHERE id = ?", (pid,))
            _hist(t, user.username, f"↺ {x['nome']} reaberto", renovacao_id=rid)
        elif acao == "dispensar":
            t.run("UPDATE ct_passos SET estado = 'dispensado', manual = 1, motivo = ? WHERE id = ?",
                  ((notas or "Dispensado manualmente")[:300], pid))
            _hist(t, user.username, f"⊘ {x['nome']} dispensado" + (f": {notas}" if notas else ""), renovacao_id=rid)
        elif acao == "aplicar":
            t.run("UPDATE ct_passos SET estado = 'pendente', aplicavel = 1, manual = 1, motivo = ? WHERE id = ?",
                  ("Aplicado manualmente", pid))
            _hist(t, user.username, f"＋ {x['nome']} passa a aplicar-se", renovacao_id=rid)
        elif acao == "automatico":
            t.run("UPDATE ct_passos SET manual = 0, estado = CASE WHEN estado = 'dispensado' THEN 'pendente' ELSE estado END "
                  "WHERE id = ?", (pid,))
        elif acao == "editar":
            prazo = str(dados.get("prazo") or "").strip()
            if prazo and not DATA_RE.match(prazo):
                raise ErroContratos("Prazo inválido.")
            t.run("UPDATE ct_passos SET prazo = ?, documento = ?, notas = CASE WHEN notas = 'npd' THEN notas ELSE ? END "
                  "WHERE id = ?", (prazo or None, str(dados.get("documento") or "").strip()[:500], notas or None, pid))
        elif acao == "novo":
            nome = str(dados.get("nome") or "").strip()[:200]
            if not nome:
                raise ErroContratos("Indique o nome do passo.")
            depois = t.one("SELECT ordem FROM ct_passos WHERE id = ?", (int(dados.get("depois") or 0),))
            ordem = (depois["ordem"] + 5) if depois else (t.val("SELECT MAX(ordem) FROM ct_passos WHERE renovacao_id = ?",
                                                                 (rid,)) or 0) + 10
            t.insert("ct_passos", {"renovacao_id": rid, "ordem": ordem, "chave": "extra", "nome": nome,
                                   "descricao": notas, "aplicavel": 1, "manual": 1, "estado": "pendente",
                                   "motivo": "Passo acrescentado nesta renovação"})
            _hist(t, user.username, f"＋ Passo acrescentado: {nome}", renovacao_id=rid)
            # renumerar
            for i, y in enumerate(t.all("SELECT id FROM ct_passos WHERE renovacao_id = ? ORDER BY ordem, id", (rid,))):
                t.run("UPDATE ct_passos SET ordem = ? WHERE id = ?", ((i + 1) * 10, y["id"]))
        elif acao == "apagar":
            if x["chave"] != "extra":
                raise ErroContratos("Só os passos acrescentados à mão podem ser apagados (os outros: dispensar).")
            t.run("DELETE FROM ct_passos WHERE id = ?", (pid,))
        else:
            raise ErroContratos("Ação inválida.")
        t.run("UPDATE ct_renovacoes SET atualizado_em = ? WHERE id = ?", (store.now(), rid))
        _estado(t, rid, user.username)


def mudar_estado_renovacao(rid: int, cancelar: bool, user, motivo: str = "") -> None:
    with store.tx() as t:
        t.run("UPDATE ct_renovacoes SET estado = ?, atualizado_em = ? WHERE id = ?",
              ("cancelada" if cancelar else "por_iniciar", store.now(), rid))
        _hist(t, user.username, ("Cancelada" if cancelar else "Reativada") + (f": {motivo}" if motivo else ""), renovacao_id=rid)
        if not cancelar:
            _estado(t, rid, user.username)


def comentar(rid: int | None, cid: int | None, texto: str, user) -> None:
    texto = texto.strip()[:4000]
    if not texto:
        raise ErroContratos("Escreva o comentário.")
    with store.tx() as t:
        _hist(t, user.username, "💬 " + texto, contrato_id=cid, renovacao_id=rid)


def apagar_renovacao(rid: int) -> None:
    with store.tx() as t:
        t.run("DELETE FROM ct_passos WHERE renovacao_id = ?", (rid,))
        t.run("DELETE FROM ct_historico WHERE renovacao_id = ?", (rid,))
        t.run("DELETE FROM ct_alertas WHERE renovacao_id = ?", (rid,))
        t.run("DELETE FROM ct_renovacoes WHERE id = ?", (rid,))


def acumulado_empresa(empresa_id: int | None, ano: int, excluir: int | None = None) -> dict:
    """CCP art. 113.º, n.º 2: adjudicacoes por ajuste direto / consulta previa a mesma entidade no ano e nos 2 anteriores."""
    if not empresa_id:
        return {"total": 0.0, "n": 0}
    with store.tx() as t:
        rs = t.all("SELECT r.id, r.ano, r.valor_sem_iva, r.procedimento FROM ct_renovacoes r JOIN ct_contratos c "
                   "ON c.id = r.contrato_id WHERE c.empresa_id = ? AND r.ano BETWEEN ? AND ? AND r.estado <> 'cancelada'",
                   (empresa_id, ano - 2, ano))
    rs = [r for r in rs if r["id"] != excluir and r["procedimento"] in ("ajuste_direto", "consulta_previa", "simplificado")]
    return {"total": sum(_f(r["valor_sem_iva"]) or 0 for r in rs), "n": len(rs)}


def renovacoes(user, filtros: dict | None = None) -> list[dict]:
    """Todas as renovacoes visiveis (com o contrato), para a lista e o calendario."""
    f = filtros or {}
    cs = {c["id"]: c for c in contratos(user, {"unidade": f.get("unidade")})}
    if not cs:
        return []
    marca = ",".join("?" * len(cs))
    with store.tx() as t:
        rs = t.all(f"SELECT * FROM ct_renovacoes WHERE contrato_id IN ({marca}) ORDER BY data_fim, id", list(cs))
        ps = t.all(f"SELECT p.* FROM ct_passos p JOIN ct_renovacoes r ON r.id = p.renovacao_id "
                   f"WHERE r.contrato_id IN ({marca}) ORDER BY p.ordem, p.id", list(cs))
    por_r = {}
    for p in ps:
        por_r.setdefault(p["renovacao_id"], []).append(p)
    h = hoje().isoformat()
    out = []
    for r in rs:
        _num_renov(r)
        c = cs[r["contrato_id"]]
        if f.get("ano") and not (str(r["ano"]) == str(f["ano"]) or ((r["data_inicio"] or "")[:4] <= str(f["ano"]) <= (r["data_fim"] or "")[:4])):
            continue
        if f.get("estado") and r["estado"] != f["estado"]:
            continue
        if f.get("procedimento") and r["procedimento"] != f["procedimento"]:
            continue
        aplic = [p for p in por_r.get(r["id"], []) if p["aplicavel"] and p["estado"] != "dispensado"]
        feitos = sum(1 for p in aplic if p["estado"] == "feito")
        atual = next((p for p in aplic if p["estado"] != "feito"), None)
        rp = (entidade(r["parceiro_id"]) or {}).get("nome") if r.get("parceiro_id") and not c["empresa"] else None
        r.update(contrato=c["titulo"], empresa=_entidade_txt(c["empresa"], rp or c["parceiro"]), unidade=c["unidade"], responsavel_nome=c["responsavel_nome"],
                 gestor_nome=c["gestor_nome"], ambito=c["ambito"], cor=None,
                 progresso=round(100 * feitos / len(aplic)) if aplic else 0, n_passos=len(aplic), n_feitos=feitos,
                 passo_atual=atual["nome"] if atual else None, passo_prazo=atual["prazo"] if atual else None,
                 atrasado=bool(atual and atual["prazo"] and atual["prazo"] < h),
                 atrasados=[p["nome"] for p in aplic if p["estado"] in ("pendente", "em_curso") and p["prazo"] and p["prazo"] < h]
                 if r["estado"] in ("por_iniciar", "em_curso") else [],
                 prazos=[{"nome": p["nome"], "prazo": p["prazo"], "estado": p["estado"]} for p in aplic if p["prazo"]],
                 procedimento_txt=nome_procedimento(r["procedimento"]))
        out.append(r)
    return out


# ============================================================================ custos (centro de custos)
AUMENTO_PADRAO = 3.0          # % por omissao para a estimativa do ano seguinte


def aumento_padrao() -> float:
    try:
        return float(store.get_setting("contratos_aumento_pct") or AUMENTO_PADRAO)
    except ValueError:
        return AUMENTO_PADRAO


def guardar_aumento_padrao(v) -> float:
    x = _num(v, "Aumento estimado (%)")
    if x is None or not -100 < x <= 1000:
        raise ErroContratos("Aumento estimado: entre -100 e 1000 %.")
    store.save_settings({"contratos_aumento_pct": str(x)})
    return x


def custo_por_ano(r: dict) -> dict:
    """ano -> (sem IVA, com IVA) de uma renovacao: pelos encargos por ano (plurianual) quando existem;
    senao todo o valor no ano da renovacao. O com IVA dos encargos segue a proporcao da renovacao."""
    sem, com = r.get("valor_sem_iva"), r.get("valor_com_iva")
    if sem is None and com is None:
        return {}
    enc = [e for e in (r.get("encargos") or []) if e.get("valor") is not None]
    if enc and sem:
        fator = (com / sem) if com is not None else 1.0
        out = {}
        for e in enc:
            a = int(e["ano"])
            v = float(e["valor"])
            x = out.get(a, (0.0, 0.0))
            out[a] = (x[0] + v, x[1] + round(v * fator, 2))
        return out
    return {int(r["ano"]): (sem or 0.0, com if com is not None else (sem or 0.0))}


def _var(atual: float | None, anterior: float | None) -> float | None:
    if not anterior or atual is None:
        return None
    return round(100 * (atual - anterior) / anterior, 1)


def historico_custos(c: dict, pct: float | None = None) -> dict:
    """Custo do contrato por ano (sem e com IVA), variacao face ao ano anterior, variacao media e estimativa
    para o ano seguinte ao ultimo (pela % indicada e pela variacao media)."""
    pct = aumento_padrao() if pct is None else pct
    anos = {}
    for r in c.get("renovacoes") or []:
        if r["estado"] == "cancelada":
            continue
        for a, (sem, com) in custo_por_ano(r).items():
            x = anos.setdefault(a, {"ano": a, "sem": 0.0, "com": 0.0, "renovacoes": []})
            x["sem"] += sem
            x["com"] += com
            if r["id"] not in [y["id"] for y in x["renovacoes"]]:
                x["renovacoes"].append({"id": r["id"], "ano": r["ano"], "estado": r["estado"]})
    linhas = [anos[a] for a in sorted(anos)]
    for i, x in enumerate(linhas):
        ant = linhas[i - 1] if i and linhas[i - 1]["ano"] == x["ano"] - 1 else None
        x["dif"] = round(x["sem"] - ant["sem"], 2) if ant else None
        x["var"] = _var(x["sem"], ant["sem"]) if ant else None
    vs = [x["var"] for x in linhas if x["var"] is not None]
    media = round(sum(vs) / len(vs), 1) if vs else None
    ult = linhas[-1] if linhas else None
    est = None
    if ult and ult["sem"]:
        fator = (ult["com"] / ult["sem"]) if ult["sem"] else 1.0
        est = {"ano": ult["ano"] + 1, "pct": pct, "sem": round(ult["sem"] * (1 + pct / 100), 2),
               "com": round(ult["sem"] * (1 + pct / 100) * fator, 2), "fator_iva": fator, "base_sem": ult["sem"],
               "media": media,
               "sem_media": round(ult["sem"] * (1 + media / 100), 2) if media is not None else None}
    return {"linhas": linhas, "media": media, "estimativa": est}


def custos(user, ano: int, unidade: int | None = None, centro: str | None = None, pct: float | None = None) -> dict:
    """Centro de custos: custo por ano de todos os processos (renovacoes nao canceladas) visiveis,
    sem e com IVA, diferenca face ao ano anterior, por contrato, unidade e centro de custo, e estimativa."""
    pct = aumento_padrao() if pct is None else pct
    cs = contratos(user, {"unidade": unidade})
    if centro:
        cs = [c for c in cs if (c.get("centro_custo") or "") == ("" if centro == "-" else centro)]
    por_ano = {}
    linhas = []
    for c in cs:
        h = historico_custos(c, pct)
        idx = {x["ano"]: x for x in h["linhas"]}
        for a, x in idx.items():
            t = por_ano.setdefault(a, {"ano": a, "sem": 0.0, "com": 0.0, "n": 0})
            t["sem"] += x["sem"]
            t["com"] += x["com"]
            t["n"] += 1
        atual, ant = idx.get(ano), idx.get(ano - 1)
        if not atual and not ant:
            continue
        sem, com = (atual or {}).get("sem"), (atual or {}).get("com")
        base = sem if sem else (ant or {}).get("sem")
        fator = ((atual or ant)["com"] / (atual or ant)["sem"]) if (atual or ant)["sem"] else 1.0
        linhas.append({"id": c["id"], "titulo": c["titulo"], "empresa": c["entidade"], "unidade": c["unidade"],
                       "centro": c.get("centro_custo"), "sem": sem, "com": com,
                       "ant_sem": (ant or {}).get("sem"), "ant_com": (ant or {}).get("com"),
                       "dif": round(sem - ant["sem"], 2) if sem is not None and ant else None,
                       "var": _var(sem, (ant or {}).get("sem")), "media": h["media"],
                       "est_sem": round(base * (1 + pct / 100), 2) if base else None,
                       "est_com": round(base * (1 + pct / 100) * fator, 2) if base else None,
                       "renovacoes": (atual or {}).get("renovacoes", [])})
    tot = {k: round(sum((x[k] or 0) for x in linhas), 2) for k in ("sem", "com", "ant_sem", "ant_com", "est_sem", "est_com")}
    tot["dif"] = round(tot["sem"] - tot["ant_sem"], 2)
    tot["var"] = _var(tot["sem"], tot["ant_sem"])
    tot["dif_com"] = round(tot["com"] - tot["ant_com"], 2)

    def grupo(chave):
        g = {}
        for x in linhas:
            k = x[chave] or "(sem)"
            y = g.setdefault(k, {"nome": k, "sem": 0.0, "com": 0.0, "ant_sem": 0.0, "n": 0})
            y["sem"] += x["sem"] or 0
            y["com"] += x["com"] or 0
            y["ant_sem"] += x["ant_sem"] or 0
            y["n"] += 1
        for y in g.values():
            y["var"] = _var(y["sem"], y["ant_sem"])
        return sorted(g.values(), key=lambda y: -y["sem"])
    anos = [por_ano[a] for a in sorted(por_ano)]
    for i, x in enumerate(anos):
        ant = anos[i - 1] if i and anos[i - 1]["ano"] == x["ano"] - 1 else None
        x["var"] = _var(x["sem"], ant["sem"]) if ant else None
    return {"ano": ano, "pct": pct, "linhas": sorted(linhas, key=lambda x: -(x["sem"] or 0)), "total": tot,
            "anos": anos[-8:], "por_unidade": grupo("unidade"), "por_centro": grupo("centro"),
            "centros": sorted({c["centro_custo"] for c in contratos(user, {"unidade": unidade}) if c.get("centro_custo")})}


# ============================================================================ avisos, dashboard, calendario
def config_alertas() -> dict:
    return {**ALERTAS_PADRAO, **_json(store.get_setting("contratos_alertas"), {})}


def guardar_alertas(f) -> None:
    dias = sorted({int(x) for x in re.findall(r"\d+", str(f.get("dias") or "")) if 0 < int(x) <= 999}, reverse=True)
    emails = ", ".join(e.strip() for e in re.split(r"[,;\s]+", str(f.get("emails") or "")) if "@" in e)
    store.save_settings({"contratos_alertas": json.dumps({
        "dias": dias or ALERTAS_PADRAO["dias"], "emails": emails,
        **{k: bool(f.get(k)) for k in ("responsavel", "gestor", "unidade", "atrasados", "portal", "email")}})})


def avisos(cs: list[dict], cfg: dict | None = None) -> list[dict]:
    """Contratos ativos cuja validade termina dentro do maior prazo de aviso sem renovacao seguinte concluida,
    ja expirados, e passos com o prazo ultrapassado."""
    cfg = cfg or config_alertas()
    maior = max(cfg["dias"] or [90])
    h = hoje().isoformat()
    out = []
    for c in cs:
        if c["estado"] != "ativo":
            continue
        base = c["atual"] or c["ultima"]
        if base and base["data_fim"]:
            seg = next((r for r in c["renovacoes"] if (r["data_inicio"] or "") > base["data_fim"]
                        and r["estado"] != "cancelada"), None)
            if not (seg and seg["estado"] == "concluida"):
                dias = (dt.date.fromisoformat(base["data_fim"]) - hoje()).days
                if dias < 0:
                    out.append({"nivel": "erro", "tipo": "expirado", "contrato": c, "renovacao": seg or base, "dias": dias,
                                "fim": base["data_fim"], "texto": f"Validade terminou há {-dias} dia(s) sem renovação concluída"})
                elif dias <= maior:
                    marco = min((d for d in cfg["dias"] if dias <= d), default=maior)
                    out.append({"nivel": "aviso" if dias > 30 else "erro", "tipo": "a_expirar", "contrato": c,
                                "renovacao": seg, "base": base, "dias": dias, "fim": base["data_fim"], "marco": marco,
                                "texto": f"Termina em {dias} dia(s)" + (
                                    f" — renovação {seg['ano']} {seg['estado_txt'].lower()}" if seg else " — renovação seguinte por criar")})
        elif not c["renovacoes"]:
            out.append({"nivel": "info", "tipo": "sem_renovacao", "contrato": c, "renovacao": None, "dias": None,
                        "texto": "Ainda sem nenhuma renovação"})
    if cfg.get("atrasados", True):
        ids = [c["id"] for c in cs if c["estado"] == "ativo"]
        if ids:
            marca = ",".join("?" * len(ids))
            with store.tx() as t:
                ps = t.all(f"SELECT p.*, r.contrato_id, r.ano FROM ct_passos p JOIN ct_renovacoes r ON r.id = p.renovacao_id "
                           f"WHERE r.contrato_id IN ({marca}) AND r.estado IN ('por_iniciar', 'em_curso') AND p.aplicavel = 1 "
                           f"AND p.estado IN ('pendente', 'em_curso') AND p.prazo IS NOT NULL AND p.prazo < ?", (*ids, h))
            cmap = {c["id"]: c for c in cs}
            for p in ps:
                out.append({"nivel": "aviso", "tipo": "atrasado", "contrato": cmap[p["contrato_id"]],
                            "renovacao": {"id": p["renovacao_id"], "ano": p["ano"]}, "passo": p,
                            "dias": (dt.date.fromisoformat(p["prazo"]) - hoje()).days,
                            "texto": f"Passo \"{p['nome']}\" com prazo ultrapassado ({p['prazo']})"})
    ordem = {"erro": 0, "aviso": 1, "info": 2}
    out.sort(key=lambda a: (ordem[a["nivel"]], a["dias"] if a["dias"] is not None else 9999))
    return out


def dados_dashboard(user, unidade: int | None = None, ano: int | None = None) -> dict:
    ano = ano or hoje().year
    cs = contratos(user, {"unidade": unidade})
    rs = renovacoes(user, {"unidade": unidade, "ano": ano})
    rs_ano = [r for r in rs if r["ano"] == ano and r["estado"] != "cancelada"]
    av = avisos(cs, {**config_alertas(), "atrasados": True})    # na Home mostram-se sempre (a opcao e para o envio)
    por_proc, por_unid = {}, {}
    for r in rs_ano:
        k = r["procedimento_txt"] if r["procedimento"] else "—"
        por_proc[k] = por_proc.get(k, 0) + 1
        x = por_unid.setdefault(r["unidade"] or "(sem unidade)", {"n": 0, "valor": 0.0, "concluidas": 0})
        x["n"] += 1
        x["valor"] += r["valor_sem_iva"] or 0
        x["concluidas"] += r["estado"] == "concluida"
    return {
        "ano": ano,
        "kpi": {"contratos": sum(1 for c in cs if c["estado"] == "ativo"),
                "renovacoes": len(rs_ano),
                "por_iniciar": sum(1 for r in rs_ano if r["estado"] == "por_iniciar"),
                "em_curso": sum(1 for r in rs_ano if r["estado"] == "em_curso"),
                "concluidas": sum(1 for r in rs_ano if r["estado"] == "concluida"),
                "a_expirar": sum(1 for a in av if a["tipo"] in ("a_expirar", "expirado")),
                "atrasados": sum(1 for a in av if a["tipo"] == "atrasado"),
                "valor": sum(r["valor_sem_iva"] or 0 for r in rs_ano),
                "valor_iva": sum(r["valor_com_iva"] or 0 for r in rs_ano)},
        "avisos": av,
        "em_curso": [r for r in rs if r["estado"] in ("por_iniciar", "em_curso")][:30],
        "por_proc": sorted(por_proc.items(), key=lambda x: -x[1]),
        "por_unid": sorted(por_unid.items()),
        "novidades": novidades(5),
    }


def calendario(user, ano: int, unidade: int | None = None) -> dict:
    cs = contratos(user, {"unidade": unidade})
    linhas = []
    ini_a, fim_a = f"{ano}-01-01", f"{ano}-12-31"
    for c in cs:
        barras = []
        for r in c["renovacoes"]:
            if r["estado"] == "cancelada" or not r["data_inicio"] or not r["data_fim"]:
                continue
            if r["data_fim"] < ini_a or r["data_inicio"] > fim_a:
                continue
            barras.append({"id": r["id"], "ano": r["ano"], "inicio": max(r["data_inicio"], ini_a),
                           "fim": min(r["data_fim"], fim_a), "inicio_real": r["data_inicio"], "fim_real": r["data_fim"],
                           "estado": r["estado"], "valor": r["valor_sem_iva"], "npd": r["npd"]})
        if barras or c["estado"] == "ativo":
            linhas.append({"id": c["id"], "titulo": c["titulo"], "empresa": c["entidade"], "unidade": c["unidade"],
                           "barras": barras, "fim": c["fim"], "dias": c["dias"]})
    ids = [b["id"] for x in linhas for b in x["barras"]]
    marcos = []
    if ids:
        marca = ",".join("?" * len(ids))
        with store.tx() as t:
            for p in t.all(f"SELECT renovacao_id, nome, prazo, estado FROM ct_passos WHERE renovacao_id IN ({marca}) "
                           f"AND aplicavel = 1 AND prazo BETWEEN ? AND ?", (*ids, ini_a, fim_a)):
                marcos.append(p)
    return {"ano": ano, "linhas": sorted(linhas, key=lambda x: (x["fim"] or "9999", x["titulo"])), "marcos": marcos}


# ============================================================================ alertas (tarefa agendada)
def _destinatarios(c: dict, cfg: dict) -> tuple[list[str], list[str]]:
    users = set()
    if cfg.get("responsavel") and c.get("responsavel"):
        users.add(c["responsavel"])
    if cfg.get("gestor") and c.get("gestor"):
        users.add(c["gestor"])
    if cfg.get("unidade") and c.get("unidade_id"):
        u = next((x for x in unidades() if x["id"] == c["unidade_id"]), None)
        if u:
            users |= set(u["membros"]) | set(u["equipa_membros"])
    extra = [e.strip() for e in (cfg.get("emails") or "").split(",") if "@" in e]
    return sorted(users), extra


def _avisar(usernames: list[str], extra: list[str], cfg: dict, titulo: str, texto: str, link: str) -> int:
    ps = pessoas()
    smtp_on = "smtp" in modulos.ativos() and store.get_setting("smtp_ativo") == "1"
    emails = list(dict.fromkeys([ps[u]["email"].lower() for u in usernames if u in ps and ps[u]["email"]] +
                                [e.lower() for e in extra]))
    n = 0
    with store.tx() as t:
        if cfg.get("portal", True):
            for u in usernames:
                if u in ps:
                    t.insert("notifications", {"user_key": ps[u]["key"], "created_at": store.now(), "evento": "contratos.alerta",
                                               "nivel": "aviso", "titulo": titulo[:255], "texto": texto[:4000],
                                               "link": link[:255], "lida": 0})
                    n += 1
        if cfg.get("email", True) and smtp_on and emails:
            t.insert("email_queue", {"created_at": store.now(), "tipo": "email", "evento": "contratos.alerta",
                                     "regra": "Contratos (Definições → Alertas)", "destinatarios": ", ".join(emails),
                                     "assunto": titulo[:255], "corpo": eventos.corpo_email(titulo, texto, link),
                                     "status": "PENDENTE", "tentativas": 0, "pedido_por": ""})
            n += len(emails)
    if cfg.get("email", True) and smtp_on and emails:
        eventos.enviar_ja_se_sem_agente()
    return n


class _Sistema:
    username = "portal"
    total = True

    def can(self, _perm):
        return True


def verificar_alertas(par: dict | None = None) -> tuple[str, str]:
    """Tarefa agendada: avisos de validade (um por marco: ex. 180, 90, 60, 30 dias), expirados e passos atrasados."""
    cfg = config_alertas()
    cs = contratos(_Sistema())
    av = avisos(cs, cfg)
    enviados = 0
    with store.tx() as t:
        ja = {(a["contrato_id"], a["tipo"], a["marco"]) for a in t.all("SELECT contrato_id, tipo, marco FROM ct_alertas")}
    for a in av:
        c = a["contrato"]
        if a["tipo"] == "a_expirar":
            marco = f"{a['fim']}:{a['marco']}"
        elif a["tipo"] == "expirado":
            marco = a["fim"]
        elif a["tipo"] == "atrasado":
            marco = f"{a['passo']['id']}:{a['passo']['prazo']}"
        else:
            continue
        if (c["id"], a["tipo"], marco) in ja:
            continue
        r = a.get("renovacao")
        link = f"/contratos/renovacoes/{r['id']}" if r and r.get("id") else f"/contratos/contratos/{c['id']}"
        titulo = f"Contrato \"{c['titulo']}\": {a['texto']}"
        texto = "\n".join(x for x in (
            f"Contrato: {c['titulo']}", f"Empresa: {c['entidade'] or '—'}", f"Unidade: {c['unidade'] or '—'}",
            f"Responsável: {c['responsavel_nome'] or '—'} · Gestor do contrato: {c['gestor_nome'] or '—'}",
            f"Fim da validade: {a.get('fim') or '—'}", a["texto"]) if x)
        users, extra = _destinatarios(c, cfg)
        enviados += _avisar(users, extra, cfg, titulo, texto, link)
        eventos.emitir("contratos.alerta", a["tipo"], titulo, texto, link)
        with store.tx() as t:
            t.insert("ct_alertas", {"contrato_id": c["id"], "renovacao_id": (r or {}).get("id"), "tipo": a["tipo"],
                                    "marco": marco, "enviado_em": store.now()})
    with store.tx() as t:
        t.run("DELETE FROM ct_alertas WHERE enviado_em < ?", (store.ago(days=800),))
    n = sum(1 for a in av if a["tipo"] != "sem_renovacao")
    return "sucesso", f"{len(cs)} contrato(s), {n} aviso(s) em aberto, {enviados} notificação(ões)/email(s) enviados."


# ============================================================================ legislacao: links, fontes, novidades
def links() -> list[dict]:
    garantir_padrao()
    with store.tx() as t:
        return t.all("SELECT * FROM ct_links ORDER BY categoria, ordem, titulo")


def guardar_link(f, lid: int | None = None) -> int:
    titulo = str(f.get("titulo") or "").strip()[:200]
    url = str(f.get("url") or "").strip()[:500]
    if not titulo:
        raise ErroContratos("Indique o título.")
    if url and not re.match(r"^https?://", url):
        raise ErroContratos("O endereço tem de começar por http:// ou https://")
    d = {"titulo": titulo, "url": url, "categoria": str(f.get("categoria") or "").strip()[:60] or "Outros",
         "descricao": str(f.get("descricao") or "").strip()[:500], "ordem": int(f.get("ordem") or 0)}
    with store.tx() as t:
        if lid:
            t.update("ct_links", lid, d)
            return lid
        return t.insert("ct_links", d)


def apagar_link(lid: int) -> None:
    with store.tx() as t:
        t.run("DELETE FROM ct_links WHERE id = ?", (lid,))


def fontes() -> list[dict]:
    with store.tx() as t:
        return t.all("SELECT id, nome, url, tipo, filtro, ativo, verificado_em, erro FROM ct_fontes ORDER BY nome")


def guardar_fonte(f, fid: int | None = None) -> int:
    nome = str(f.get("nome") or "").strip()[:150]
    url = str(f.get("url") or "").strip()[:500]
    if not nome or not re.match(r"^https?://", url):
        raise ErroContratos("Indique o nome e o endereço (http:// ou https://).")
    d = {"nome": nome, "url": url, "tipo": "pagina" if f.get("tipo") == "pagina" else "rss",
         "filtro": str(f.get("filtro") or "").strip()[:500], "ativo": 1 if f.get("ativo") else 0}
    with store.tx() as t:
        if fid:
            antigo = t.one("SELECT url FROM ct_fontes WHERE id = ?", (fid,))
            if antigo and antigo["url"] != url:
                d.update(assinatura=None, vistos=None)
            t.update("ct_fontes", fid, d)
            return fid
        return t.insert("ct_fontes", d)


def apagar_fonte(fid: int) -> None:
    with store.tx() as t:
        t.run("UPDATE ct_novidades SET fonte_id = NULL WHERE fonte_id = ?", (fid,))
        t.run("DELETE FROM ct_fontes WHERE id = ?", (fid,))


def novidades(limite: int = 100) -> list[dict]:
    garantir_padrao()
    with store.tx() as t:
        ns = t.all("SELECT n.*, f.nome AS fonte FROM ct_novidades n LEFT JOIN ct_fontes f ON f.id = n.fonte_id "
                   "ORDER BY n.id DESC LIMIT ?", (limite,))
    lim = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    for n in ns:
        n["nova"] = (n["criado_em"] or "")[:10] >= lim
    return ns


def guardar_novidade(f, por: str, nid: int | None = None) -> int:
    titulo = str(f.get("titulo") or "").strip()[:500]
    link = str(f.get("link") or "").strip()[:500]
    if not titulo:
        raise ErroContratos("Indique o título.")
    if link and not re.match(r"^https?://", link):
        raise ErroContratos("O endereço tem de começar por http:// ou https://")
    pub = str(f.get("publicado") or "").strip()
    d = {"titulo": titulo, "link": link, "publicado": pub if DATA_RE.match(pub) else None,
         "resumo": str(f.get("resumo") or "").strip()[:4000]}
    with store.tx() as t:
        if nid:
            t.update("ct_novidades", nid, d)
            return nid
        return t.insert("ct_novidades", {**d, "criado_em": store.now(), "criado_por": por})


def apagar_novidade(nid: int) -> None:
    with store.tx() as t:
        t.run("DELETE FROM ct_novidades WHERE id = ?", (nid,))


def _texto_xml(el, *nomes) -> str:
    for n in nomes:
        x = el.find(n)
        if x is not None:
            if x.text and x.text.strip():
                return x.text.strip()
            if x.get("href"):
                return x.get("href")
    return ""


def _itens_feed(conteudo: bytes) -> list[dict]:
    if b"<!ENTITY" in conteudo[:4000].upper():
        raise ErroContratos("feed com entidades XML (recusado)")
    raiz = ET.fromstring(conteudo)
    atom = "{http://www.w3.org/2005/Atom}"
    out = []
    for it in raiz.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        out.append({"titulo": _texto_xml(it, "title", f"{atom}title"),
                    "link": _texto_xml(it, "link", f"{atom}link", "guid", f"{atom}id"),
                    "data": _texto_xml(it, "pubDate", f"{atom}updated", f"{atom}published",
                                       "{http://purl.org/dc/elements/1.1/}date"),
                    "resumo": re.sub(r"<[^>]+>", " ", _texto_xml(it, "description", f"{atom}summary", f"{atom}content"))[:1500]})
    return out


def _data_iso(s: str) -> str | None:
    s = (s or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(s).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return None


def verificar_fontes(par: dict | None = None) -> tuple[str, str]:
    """Tarefa agendada: le as fontes (RSS/Atom, ou paginas) e regista as novidades (filtradas pelas palavras)."""
    garantir_padrao()
    with store.tx() as t:
        fs = t.all("SELECT * FROM ct_fontes WHERE ativo = 1")
    novas, erros = 0, []
    for f in fs:
        try:
            req = urllib.request.Request(f["url"], headers={"User-Agent": "portal-contratos/1.0"})
            with urllib.request.urlopen(req, timeout=25) as resp:  # noqa: S310 - endereco configurado pelo admin
                conteudo = resp.read(4 * 1024 * 1024)
            palavras = [p.strip().lower() for p in re.split(r"[,;\n]+", f["filtro"] or "") if p.strip()]
            criar = []
            if f["tipo"] == "rss":
                vistos = _json(f["vistos"], None)
                primeira = vistos is None
                vistos = set(vistos or [])
                for it in _itens_feed(conteudo):
                    chave = it["link"] or it["titulo"]
                    if not chave or chave in vistos:
                        continue
                    vistos.add(chave)
                    if palavras and not any(p in (it["titulo"] + " " + it["resumo"]).lower() for p in palavras):
                        continue
                    criar.append(it)
                if primeira:
                    criar = criar[:10]
                upd = {"vistos": json.dumps(sorted(vistos)[-2000:]), "assinatura": None}
            else:
                texto = re.sub(r"\s+", " ", re.sub(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", " ",
                                                    conteudo.decode("utf-8", "replace"), flags=re.S | re.I))
                if palavras:
                    texto = " ".join(s for s in re.split(r"(?<=[.!?])\s+", texto) if any(p in s.lower() for p in palavras))
                ass = hashlib.sha256(texto.encode()).hexdigest()
                if f["assinatura"] and f["assinatura"] != ass:
                    criar.append({"titulo": f"Página alterada: {f['nome']}", "link": f["url"], "data": hoje().isoformat(),
                                  "resumo": "O conteúdo da página mudou desde a última verificação."})
                upd = {"assinatura": ass}
            with store.tx() as t:
                for it in criar:
                    t.insert("ct_novidades", {"fonte_id": f["id"], "titulo": (it["titulo"] or "(sem título)")[:500],
                                              "link": (it["link"] or "")[:500], "publicado": _data_iso(it["data"]),
                                              "resumo": it["resumo"].strip()[:4000], "criado_em": store.now(),
                                              "criado_por": "portal"})
                t.update("ct_fontes", f["id"], {**upd, "verificado_em": store.now(), "erro": None})
            for it in criar:
                eventos.emitir("contratos.legislacao", "novidade", f"Contratação pública: {it['titulo'][:200]}",
                               f"Fonte: {f['nome']}\n{it['resumo'][:800]}", "/contratos/legislacao")
            novas += len(criar)
        except Exception as exc:  # noqa: BLE001 - uma fonte com erro nao para as outras
            erros.append(f"{f['nome']}: {exc}")
            with store.tx() as t:
                t.update("ct_fontes", f["id"], {"verificado_em": store.now(), "erro": str(exc)[:500]})
    if not fs:
        return "sucesso", "Sem fontes ativas (Contratos → Legislação → Fontes vigiadas): nada a verificar."
    msg = f"{len(fs)} fonte(s), {novas} novidade(s)" + (f"; erros: {'; '.join(erros)}" if erros else "")
    # estados do agendamento: sucesso / aviso / erro (outro valor conta como falha)
    return ("erro" if len(erros) == len(fs) else "aviso" if erros else "sucesso"), msg


# ============================================================================ ficha tecnica (especificacoes, PDF p/ eAvalia)
# Ficha dinamica: colunas a escolha (ex. Descricao / Qtd, ou Produto / Quant. / CSI / Metrica) e linhas agrupadas em
# seccoes com titulo e periodo (ex. "Contrato 3577425" · "De 1 de maio de 2026 a 30 de abril de 2027").
# Guarda-se em ct_fichas.linhas como JSON {"colunas": [...], "secoes": [{"titulo", "periodo", "linhas": [[...]]}]};
# fichas antigas (lista de {"descricao", "qtd"}) sao convertidas ao ler.
FICHA_TITULO = "Especificações técnicas"
FICHA_COLUNAS = ["Descrição", "Qtd"]
FICHA_MAX_COLUNAS = 8
# fontes procuradas para o PDF (Carlito = metricas do Calibri); sem nenhuma usa-se a Helvetica do PDF (so latin-1)
FICHA_FONTES = (
    ("/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf", "/usr/share/fonts/truetype/crosextra/Carlito-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf", "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf"),
)


def _ficha_tabela(v) -> dict:
    """Normaliza colunas/seccoes (aceita o formato antigo: lista de {descricao, qtd})."""
    if isinstance(v, list):
        v = {"colunas": FICHA_COLUNAS, "secoes": [{"titulo": "", "periodo": "",
                                                    "linhas": [[x.get("descricao", ""), x.get("qtd", "")] for x in v]}]}
    v = v if isinstance(v, dict) else {}
    cols = [str(x or "").strip()[:80] for x in (v.get("colunas") or [])][:FICHA_MAX_COLUNAS] or list(FICHA_COLUNAS)
    n = len(cols)
    secoes = []
    for s in v.get("secoes") or []:
        linhas = []
        for ln in s.get("linhas") or []:
            ln = [str(x if x is not None else "").strip()[:1000] for x in (ln or [])][:n]
            ln += [""] * (n - len(ln))
            if any(ln):
                linhas.append(ln)
        tit, per = str(s.get("titulo") or "").strip()[:200], str(s.get("periodo") or "").strip()[:200]
        if linhas or tit or per:
            secoes.append({"titulo": tit, "periodo": per, "linhas": linhas})
    return {"colunas": cols, "secoes": secoes}


def ficha(cid: int) -> dict | None:
    """Ficha tecnica guardada do contrato (None se ainda nao tem)."""
    with store.tx() as t:
        f = t.one("SELECT * FROM ct_fichas WHERE contrato_id = ?", (cid,))
    if f:
        f.update(_ficha_tabela(_json(f["linhas"], [])))
        f["n_linhas"] = sum(len(s["linhas"]) for s in f["secoes"])
    return f


def ficha_dados(f, c: dict) -> dict:
    """Le a ficha do formulario: titulo, subtitulo, notas e a tabela (campo 'tabela' em JSON, montado no browser)."""
    return {"titulo": (f.get("titulo") or "").strip()[:200] or FICHA_TITULO,
            "subtitulo": (f.get("subtitulo") or "").strip()[:300],
            **_ficha_tabela(_json(f.get("tabela"), {})), "notas": (f.get("notas") or "").strip()[:20000]}


def _ficha_vazia(d: dict) -> bool:
    return not any(s["linhas"] for s in d["secoes"]) and not d["notas"]


def guardar_ficha(cid: int, d: dict, por: str) -> None:
    if _ficha_vazia(d):
        raise ErroContratos("Indique pelo menos uma linha ou o texto das especificações.")
    v = {"titulo": d["titulo"], "subtitulo": d["subtitulo"] or None,
         "linhas": json.dumps({"colunas": d["colunas"], "secoes": d["secoes"]}, ensure_ascii=False),
         "notas": d["notas"] or None, "atualizado_em": store.now(), "atualizado_por": por}
    with store.tx() as t:
        fid = t.val("SELECT id FROM ct_fichas WHERE contrato_id = ?", (cid,))
        if fid:
            t.update("ct_fichas", fid, v)
        else:
            t.insert("ct_fichas", {"contrato_id": cid, **v})
        _hist(t, por, "Ficha técnica atualizada", contrato_id=cid)


def apagar_ficha(cid: int, por: str) -> None:
    with store.tx() as t:
        t.run("DELETE FROM ct_fichas WHERE contrato_id = ?", (cid,))
        _hist(t, por, "Ficha técnica apagada", contrato_id=cid)


# ---------------------------------------------------------------------------- importar de PDF
def _limpa(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def ficha_importar_pdf(conteudo: bytes) -> dict:
    """Le um PDF de especificacoes: titulo (texto acima da 1.a tabela, o maior primeiro), colunas (1.a linha da
    1.a tabela) e seccoes (cada tabela seguinte; uma 1.a linha com celulas unidas = titulo + periodo da seccao).
    O texto depois das tabelas vai para as notas. Sem tabelas, todo o texto vai para as notas."""
    try:
        import pdfplumber
    except ImportError as exc:
        raise ErroContratos("Falta o pacote Python pdfplumber (está no requirements.txt: atualizar o portal "
                            "com instalar.sh --atualizar ou reiniciar o contentor).") from exc
    import io
    if not conteudo.startswith(b"%PDF"):
        raise ErroContratos("O ficheiro não é um PDF.")
    tabelas, cabecalho, fim = [], [], []
    try:
        with pdfplumber.open(io.BytesIO(conteudo)) as pdf:
            for i, pg in enumerate(pdf.pages[:30]):
                ts = sorted(pg.find_tables(), key=lambda t: t.bbox[1])
                for t in ts:
                    linhas = [[_limpa(x) for x in ln] for ln in t.extract()]
                    # celulas unidas vem como None: guardar quantas celulas reais tem cada linha
                    reais = [sum(1 for x in ln if x is not None) for ln in t.extract()]
                    tabelas.append({"linhas": linhas, "reais": reais})
                topo = ts[0].bbox[1] if ts else pg.height
                base = ts[-1].bbox[3] if ts else pg.height
                fora = pg.filter(lambda o: o.get("object_type") != "char" or not any(
                    t.bbox[0] <= o["x0"] <= t.bbox[2] and t.bbox[1] <= o["top"] <= t.bbox[3] for t in ts))
                for ln in fora.extract_text_lines():
                    txt = _limpa(ln["text"])
                    if not txt:
                        continue
                    tam = max((c["size"] for c in ln.get("chars", [])), default=0)
                    if i == 0 and ln["top"] < topo:
                        cabecalho.append((txt, tam))
                    elif ln["top"] > base or not ts:
                        fim.append(txt)
    except ErroContratos:
        raise
    except Exception as exc:     # PDF cifrado / estragado
        raise ErroContratos(f"Não foi possível ler o PDF: {exc}") from exc
    titulo, subtitulo = "", ""
    if cabecalho:
        maior = max(t for _, t in cabecalho)
        titulo = " ".join(x for x, t in cabecalho if t >= maior - 0.5)
        subtitulo = " ".join(x for x, t in cabecalho if t < maior - 0.5)
        titulo = titulo.capitalize() if titulo.isupper() else titulo
        subtitulo = subtitulo.capitalize() if subtitulo.isupper() else subtitulo
    tabelas = [t for t in tabelas if any(any(x for x in ln) for ln in t["linhas"])]
    if not tabelas:
        return {"titulo": titulo or FICHA_TITULO, "subtitulo": subtitulo, "colunas": list(FICHA_COLUNAS), "secoes": [],
                "notas": "\n".join(fim)}
    primeira = tabelas[0]
    colunas = [x for x in primeira["linhas"][0] if x] or list(FICHA_COLUNAS)
    n = len(colunas)
    corpo = [{"linhas": primeira["linhas"][1:], "reais": primeira["reais"][1:]}] + tabelas[1:]
    secoes = []
    for t in corpo:     # cada tabela comeca uma seccao nova (as seccoes sao tabelas separadas no PDF)
        sec = {"titulo": "", "periodo": "", "linhas": []}
        secoes.append(sec)
        for ln, reais in zip(t["linhas"], t["reais"]):
            vals = [x for x in ln if x]
            if not vals:
                continue
            # cabecalho de seccao: linha com celulas unidas (menos celulas reais que colunas) e ate 2 textos
            if n > 1 and reais < n and len(vals) <= 2:
                if sec["linhas"] or sec["titulo"]:
                    sec = {"titulo": "", "periodo": "", "linhas": []}
                    secoes.append(sec)
                sec["titulo"], sec["periodo"] = vals[0], (vals[1] if len(vals) > 1 else "")
                continue
            if len(ln) == n:
                sec["linhas"].append(ln)
            else:
                # tabela com outra grelha: usam-se as celulas com texto, pela ordem
                sec["linhas"].append((vals + [""] * n)[:n])
    secoes = [s for s in secoes if s["linhas"] or s["titulo"]]
    return {"titulo": titulo or FICHA_TITULO, "subtitulo": subtitulo,
            **_ficha_tabela({"colunas": colunas, "secoes": secoes}), "notas": "\n".join(fim)}


# ---------------------------------------------------------------------------- PDF
def ficha_pdf(d: dict) -> bytes:
    """PDF A4 da ficha: titulo, subtitulo (versaletes), tabela com as colunas da ficha, uma tabela por seccao
    (cabecalho verde com titulo e periodo) e o texto livre."""
    try:
        from fpdf import FPDF
        from fpdf.fonts import FontFace
    except ImportError as exc:
        raise ErroContratos("Falta o pacote Python fpdf2 (está no requirements.txt: atualizar o portal "
                            "com instalar.sh --atualizar ou reiniciar o contentor).") from exc
    import os
    pdf = FPDF(format="A4")
    pdf.set_margins(20, 20, 20)
    pdf.set_auto_page_break(True, 20)
    pdf.set_title(d["titulo"])
    if d.get("subtitulo"):
        pdf.set_subject(d["subtitulo"])
    fonte = next((x for x in FICHA_FONTES if all(os.path.exists(p) for p in x)), None)
    if fonte:
        pdf.add_font("Ficha", "", fonte[0])
        pdf.add_font("Ficha", "B", fonte[1])
        fam = "Ficha"

        def txt(s):
            return s or ""
    else:
        fam = "Helvetica"
        trocas = {"€": "EUR", "–": "-", "—": "-", "“": '"', "”": '"', "‘": "'", "’": "'", "…": "...", "•": "-"}

        def txt(s):
            s = "".join(trocas.get(ch, ch) for ch in (s or ""))
            return s.encode("latin-1", "replace").decode("latin-1")
    pdf.add_page()
    largura = pdf.w - pdf.l_margin - pdf.r_margin
    pdf.set_font(fam, "B", 16)
    pdf.set_text_color(31, 56, 100)
    pdf.multi_cell(largura, 9, txt(d["titulo"]), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    sub = txt(d.get("subtitulo"))
    if sub:   # versaletes: maiusculas grandes, minusculas em maiusculas pequenas; se nao couber, texto normal
        pdf.set_text_color(68, 114, 196)
        grande, pequena = 14, 11
        runs = []
        for ch in sub:
            tam = pequena if ch.islower() else grande
            if runs and runs[-1][1] == tam:
                runs[-1][0] += ch.upper()
            else:
                runs.append([ch.upper(), tam])
        total = 0.0
        for s, tam in runs:
            pdf.set_font(fam, "", tam)
            total += pdf.get_string_width(s)
        if total <= largura:
            pdf.set_x(pdf.l_margin + (largura - total) / 2)
            for s, tam in runs:
                pdf.set_font(fam, "", tam)
                pdf.cell(pdf.get_string_width(s), 8, s)
            pdf.ln(8)
        else:
            pdf.set_font(fam, "", 12)
            pdf.multi_cell(largura, 7, sub, align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)
    pdf.set_text_color(0, 0, 0)
    cols = d["colunas"]
    n = len(cols)
    secoes = [s for s in d["secoes"] if s["linhas"] or s["titulo"] or s["periodo"]]
    if secoes:
        todas = [ln for s in secoes for ln in s["linhas"]]
        # larguras: pelo texto mais comprido de cada coluna (limitado), a 1.a coluna e a de descricao
        pdf.set_font(fam, "", 10.5)
        pesos = []
        for j, nome in enumerate(cols):
            larg = [pdf.get_string_width(txt(ln[j])) for ln in todas] + [pdf.get_string_width(txt(nome)) * 1.15]
            pesos.append(min(max(larg), largura * 0.55) + 6)
        tot = sum(pesos)
        larguras = [p * largura / tot for p in pesos]
        numerica = [all(re.fullmatch(r"[\d.,% ]*", ln[j] or "") for ln in todas) for j in range(n)]
        alinh = ["CENTER" if numerica[j] else "LEFT" for j in range(n)]
        verde = (146, 208, 80)
        cab = FontFace(emphasis="BOLD", fill_color=verde, color=(0, 0, 0))
        pdf.set_draw_color(0, 0, 0)
        pdf.set_line_width(0.2)
        corrida = len(secoes) == 1 and not secoes[0]["titulo"] and not secoes[0]["periodo"]

        def linhas_tab(tab, s):
            for ln in s["linhas"]:
                r = tab.row()
                for j, v in enumerate(ln):
                    r.cell(txt(v), align=alinh[j])

        opts = dict(width=largura, col_widths=larguras, line_height=5.5, padding=(1, 1.5), text_align=alinh)
        with pdf.table(headings_style=cab, **opts) as tab:
            r = tab.row()
            for nome in cols:
                r.cell(txt(nome), align="CENTER")
            if corrida:
                linhas_tab(tab, secoes[0])
        if not corrida:
            esq = max(1, n // 2)
            for s in secoes:
                pdf.ln(4)
                tem_cab = bool(s["titulo"] or s["periodo"])
                with pdf.table(headings_style=cab, first_row_as_headings=tem_cab, **opts) as tab:
                    if tem_cab:
                        r = tab.row()
                        if n > 1:
                            r.cell(txt(s["titulo"]), colspan=esq, align="LEFT")
                            r.cell(txt(s["periodo"]), colspan=n - esq, align="CENTER")
                        else:
                            r.cell(txt(" · ".join(x for x in (s["titulo"], s["periodo"]) if x)))
                    linhas_tab(tab, s)
        pdf.ln(6)
    if d.get("notas"):
        pdf.set_font(fam, "", 10.5)
        pdf.multi_cell(largura, 5.5, txt(d["notas"]), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def ficha_nome_ficheiro(d: dict) -> str:
    base = d.get("subtitulo") or d.get("titulo") or ""
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode())
    return f"Especificacoes_tecnicas_{base.strip('_')[:80] or 'contrato'}.pdf"
