# agents/agent2/base_conhecimento.py
#
# 3ª etapa (RAG): transforma o que está gravado no banco em "documentos" de texto.
# Cada documento é um pedaço de conhecimento que pode ser recuperado na busca
# (simples ou semântica) e enviado ao LLM como contexto:
#   - uma conta a pagar (movimento + parcelas + despesas)
#   - um fornecedor / faturado (com quantas notas e quanto soma)
#   - uma classificação de despesa (com subcategorias e totais)
#   - um RESUMO GERAL com totais calculados pelo código (o LLM não precisa somar)
import hashlib
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from agents.agent1.manipulacao_dados import CATEGORIAS_DESPESA
from database import (PESSOA_FATURADO, STATUS_ATIVO, Classificacao, MovimentoContas,
                      Pessoa, fmt_data, formata_documento, rotulo_documento)

# limite de contas lidas do banco (as mais recentes); evita prompt/embedding gigante
MAX_MOVIMENTOS = 2000

MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]


def brl(valor) -> str:
    """Decimal/float -> 'R$ 1.234,56'."""
    if valor is None:
        return "valor não informado"
    texto = f"{Decimal(str(valor)):,.2f}"
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


def _mes_ano(d) -> str:
    return f"{MESES[d.month - 1]} de {d.year}" if d else ""


def _data_extenso(d) -> str:
    return f"{fmt_data(d)} ({_mes_ano(d)})" if d else "não informada"


def _situacao(status) -> str:
    return "ATIVO" if status == STATUS_ATIVO else "INATIVO (excluído logicamente; não entra nos totais)"


def _hash(texto: str) -> str:
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _doc(chave, tipo, titulo, texto, ref_id=None, texto_indice=None):
    """texto: o que vai para o LLM. texto_indice: o que vira embedding (sem informação
    que muda sozinha com o passar dos dias, para não refazer o vetor todo dia)."""
    texto_indice = texto_indice or texto
    return {"chave": chave, "tipo": tipo, "titulo": titulo, "texto": texto,
            "texto_indice": texto_indice, "id": ref_id, "hash": _hash(texto_indice)}


# ---------------------------------------------------------------- documentos
def _texto_movimento(m, hoje=None):
    """Com hoje: inclui quantos dias faltam para cada vencimento (texto do LLM).
    Sem hoje: texto estável, usado no índice de embeddings."""
    forn, fat = m.pessoa, m.faturado
    forn_txt = forn.razao_social
    if forn.nome_fantasia:
        forn_txt += f" (nome fantasia {forn.nome_fantasia})"
    if forn.documento:
        forn_txt += f", {rotulo_documento(forn.documento)} {formata_documento(forn.documento)}"
    fat_txt = fat.razao_social
    if fat.documento:
        fat_txt += f", {rotulo_documento(fat.documento, 'CPF')} {formata_documento(fat.documento)}"

    parcelas = []
    for p in m.parcelas:
        if hoje is None:
            situacao = None
        elif p.data_vencimento is None:
            situacao = "sem vencimento informado"
        elif p.data_vencimento < hoje:
            situacao = "vencimento já passou"
        else:
            situacao = f"vence em {(p.data_vencimento - hoje).days} dia(s)"
        linha = (f"parcela {p.identificacao} de {brl(p.valor)}, vencimento "
                 f"{_data_extenso(p.data_vencimento)}")
        parcelas.append(f"{linha}, {situacao}" if situacao else linha)

    despesas = ", ".join(c.descricao for c in m.classificacoes) or "não classificada"
    tipo = "Conta a pagar" if m.tipo == "APAGAR" else "Conta a receber"
    return (
        f"{tipo} (movimento ID {m.id}). Nota fiscal nº {m.numero_documento or 'não informado'}, "
        f"emitida em {_data_extenso(m.data_emissao)}. "
        f"Fornecedor: {forn_txt}. Faturado (quem paga): {fat_txt}. "
        f"Classificação da despesa: {despesas}. "
        f"Produtos/serviços: {m.descricao or 'não informados'}. "
        f"Valor total: {brl(m.valor_total)}. "
        f"Parcelas ({len(m.parcelas)}): {'; '.join(parcelas) or 'nenhuma'}. "
        f"Situação do lançamento: {_situacao(m.status)}."
    )


def _texto_pessoa(p, qtd, total):
    papel = "Faturado (quem recebe a cobrança e paga)" if p.tipo == PESSOA_FATURADO \
        else "Fornecedor (cliente-fornecedor, emitente das notas)"
    texto = f"{papel} - pessoa ID {p.id}: {p.razao_social}."
    if p.nome_fantasia:
        texto += f" Nome fantasia: {p.nome_fantasia}."
    if p.documento:
        texto += (f" {rotulo_documento(p.documento, 'CPF' if p.tipo == PESSOA_FATURADO else 'CNPJ')}:"
                  f" {formata_documento(p.documento)}.")
    texto += f" Cadastro: {_situacao(p.status)}."
    texto += f" Contas a pagar ativas ligadas a esta pessoa: {qtd}, somando {brl(total)}."
    return texto


def _texto_classificacao(c, qtd, total):
    subs = CATEGORIAS_DESPESA.get(c.descricao)
    texto = f"Classificação de {c.tipo} - ID {c.id}: {c.descricao}."
    if subs:
        texto += f" Inclui: {'; '.join(subs)}."
    texto += f" Cadastro: {_situacao(c.status)}."
    texto += f" Contas a pagar ativas com esta classificação: {qtd}, somando {brl(total)}."
    return texto


def _texto_resumo(ativos, hoje):
    """Totais calculados aqui, no código: o LLM só interpreta (não erra conta)."""
    if not ativos:
        return "RESUMO GERAL DO BANCO: não há contas a pagar ativas lançadas."

    total = sum((m.valor_total for m in ativos), Decimal("0"))
    por_despesa, por_forn, por_mes = defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal)
    qtd_despesa, qtd_forn = defaultdict(int), defaultdict(int)
    for m in ativos:
        for c in m.classificacoes:
            por_despesa[c.descricao] += m.valor_total
            qtd_despesa[c.descricao] += 1
        por_forn[m.pessoa.razao_social] += m.valor_total
        qtd_forn[m.pessoa.razao_social] += 1
        if m.data_emissao:
            por_mes[(m.data_emissao.year, m.data_emissao.month)] += m.valor_total

    parcelas = [p for m in ativos for p in m.parcelas if p.status == STATUS_ATIVO]
    vencidas = [p for p in parcelas if p.data_vencimento and p.data_vencimento < hoje]
    proximas = [p for p in parcelas
                if p.data_vencimento and hoje <= p.data_vencimento <= hoje + timedelta(days=30)]

    linhas = [
        f"RESUMO GERAL DO BANCO (calculado pelo sistema em {fmt_data(hoje)}; considera só registros ATIVOS).",
        f"Contas a pagar lançadas: {len(ativos)}, valor total {brl(total)}.",
        f"Parcelas: {len(parcelas)} no total; {len(vencidas)} com vencimento já passado "
        f"({brl(sum((p.valor for p in vencidas), Decimal('0')))}); {len(proximas)} vencendo nos "
        f"próximos 30 dias ({brl(sum((p.valor for p in proximas), Decimal('0')))}).",
        "Total por classificação de despesa: " + "; ".join(
            f"{d}: {brl(v)} em {qtd_despesa[d]} nota(s)"
            for d, v in sorted(por_despesa.items(), key=lambda x: -x[1])) + ".",
        "Total por fornecedor (maiores primeiro): " + "; ".join(
            f"{f}: {brl(v)} em {qtd_forn[f]} nota(s)"
            for f, v in sorted(por_forn.items(), key=lambda x: -x[1])[:15]) + ".",
    ]
    if por_mes:
        linhas.append("Total por mês de emissão: " + "; ".join(
            f"{MESES[mes - 1]} de {ano}: {brl(v)}" for (ano, mes), v in sorted(por_mes.items())) + ".")
    return " ".join(linhas)


def montar_documentos(db, hoje: date = None):
    """Lê o banco e devolve (documentos, resumo). O resumo vai sempre no contexto;
    os documentos são os candidatos da busca (simples ou semântica)."""
    hoje = hoje or date.today()
    movimentos = list(db.scalars(
        select(MovimentoContas)
        .options(selectinload(MovimentoContas.pessoa),
                 selectinload(MovimentoContas.faturado),
                 selectinload(MovimentoContas.parcelas),
                 selectinload(MovimentoContas.classificacoes))
        .order_by(MovimentoContas.id.desc())
        .limit(MAX_MOVIMENTOS)))
    pessoas = list(db.scalars(select(Pessoa).order_by(Pessoa.id)))
    classificacoes = list(db.scalars(select(Classificacao).order_by(Classificacao.id)))

    ativos = [m for m in movimentos if m.status == STATUS_ATIVO]
    qtd_pessoa, tot_pessoa = defaultdict(int), defaultdict(Decimal)
    qtd_classif, tot_classif = defaultdict(int), defaultdict(Decimal)
    for m in ativos:
        for pid in {m.pessoa_id, m.faturado_id}:
            qtd_pessoa[pid] += 1
            tot_pessoa[pid] += m.valor_total
        for c in m.classificacoes:
            qtd_classif[c.id] += 1
            tot_classif[c.id] += m.valor_total

    docs = []
    for m in movimentos:
        docs.append(_doc(f"movimento:{m.id}", "Conta a pagar",
                         f"NF {m.numero_documento or '-'} · {m.pessoa.razao_social}",
                         _texto_movimento(m, hoje), m.id, _texto_movimento(m)))
    for p in pessoas:
        tipo = "Faturado" if p.tipo == PESSOA_FATURADO else "Fornecedor"
        docs.append(_doc(f"pessoa:{p.id}", tipo, p.razao_social,
                         _texto_pessoa(p, qtd_pessoa[p.id], tot_pessoa[p.id]), p.id))
    for c in classificacoes:
        docs.append(_doc(f"classificacao:{c.id}", "Classificação", c.descricao,
                         _texto_classificacao(c, qtd_classif[c.id], tot_classif[c.id]), c.id))

    return docs, _texto_resumo(ativos, hoje)
