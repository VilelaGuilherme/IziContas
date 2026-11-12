# agents/agent1/manipulacao_dados.py
import os
import time
from enum import Enum
from typing import List, Optional

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

MAX_RETRIES = 2            # tentativas por modelo
RETRY_DELAY_SECONDS = 3

# Limites de tempo. A extração inteira (todas as tentativas, em todos os modelos)
# precisa terminar ANTES do timeout do gunicorn; senão o gunicorn mata o processo
# no meio do pedido, o Render devolve uma página "502" e a tela não recebe a
# mensagem de erro (era a causa do "Erro na extração." sem explicação).
TEMPO_TOTAL_SEGUNDOS = int(os.environ.get("GEMINI_TEMPO_TOTAL", "90"))
TEMPO_POR_CHAMADA_SEGUNDOS = int(os.environ.get("GEMINI_TEMPO_CHAMADA", "60"))

# Se o modelo principal estiver sobrecarregado (503), tenta o próximo da lista.
MODELO_PRINCIPAL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
MODELOS_RESERVA = ["gemini-3.5-flash-lite"]

# Categorias de DESPESA (conforme o enunciado da atividade).
# Com o tempo vão surgir mais: basta adicionar aqui que o prompt e o schema
# do Gemini se atualizam sozinhos.
CATEGORIAS_DESPESA = {
    "INSUMOS AGRÍCOLAS": [
        "Sementes", "Fertilizantes", "Defensivos Agrícolas", "Corretivos",
    ],
    "MANUTENÇÃO E OPERAÇÃO": [
        "Combustíveis e Lubrificantes",
        "Peças, Parafusos, Componentes Mecânicos",
        "Manutenção de Máquinas e Equipamentos",
        "Pneus, Filtros, Correias",
        "Ferramentas e Utensílios",
    ],
    "RECURSOS HUMANOS": ["Mão de Obra Temporária", "Salários e Encargos"],
    "SERVIÇOS OPERACIONAIS": [
        "Frete e Transporte", "Colheita Terceirizada",
        "Secagem e Armazenagem", "Pulverização e Aplicação",
    ],
    "INFRAESTRUTURA E UTILIDADES": [
        "Energia Elétrica", "Arrendamento de Terras",
        "Construções e Reformas", "Materiais de Construção",
    ],
    "ADMINISTRATIVAS": [
        "Honorários (Contábeis, Advocatícios, Agronômicos)",
        "Despesas Bancárias e Financeiras",
    ],
    "SEGUROS E PROTEÇÃO": [
        "Seguro Agrícola", "Seguro de Ativos (Máquinas/Veículos)",
        "Seguro Prestamista",
    ],
    "IMPOSTOS E TAXAS": ["ITR, IPTU, IPVA, INCRA-CCIR"],
    "INVESTIMENTOS": [
        "Aquisição de Máquinas e Implementos", "Aquisição de Veículos",
        "Aquisição de Imóveis", "Infraestrutura Rural",
    ],
}

CategoriaDespesa = Enum("CategoriaDespesa", {c: c for c in CATEGORIAS_DESPESA})


# ---- Schema do JSON (o Gemini é obrigado a devolver exatamente isto) ----
class Fornecedor(BaseModel):
    razao_social: Optional[str] = Field(description="Razão social do emitente da nota")
    nome_fantasia: Optional[str] = Field(description="Nome fantasia do emitente, se houver")
    cnpj: Optional[str] = Field(description="CNPJ do emitente")


class Faturado(BaseModel):
    nome_completo: Optional[str] = Field(description="Nome completo do destinatário")
    cpf: Optional[str] = Field(description="CPF do destinatário (null se for pessoa jurídica)")


class Parcela(BaseModel):
    numero: int = Field(description="Número da parcela, começando em 1")
    valor: Optional[float] = Field(description="Valor da parcela, sem símbolo de moeda")
    data_vencimento: Optional[str] = Field(description="Vencimento no formato DD/MM/AAAA")


class NotaFiscal(BaseModel):
    fornecedor: Fornecedor
    faturado: Faturado
    numero_nota_fiscal: Optional[str]
    data_emissao: Optional[str] = Field(description="Formato DD/MM/AAAA")
    descricao_produtos: List[str] = Field(description="Uma descrição por produto/serviço")
    parcelas: List[Parcela]
    valor_total: Optional[float] = Field(description="VALOR TOTAL DA NOTA, sem símbolo de moeda")
    tipo_despesa: List[CategoriaDespesa] = Field(
        description="Categoria(s) da despesa, inferida(s) a partir dos produtos"
    )


def _texto_categorias() -> str:
    linhas = []
    for categoria, subs in CATEGORIAS_DESPESA.items():
        linhas.append(f"- {categoria}: {'; '.join(subs)}")
    return "\n".join(linhas)


PROMPT_EXTRACAO = f"""
Você é um assistente especializado em extrair dados de notas fiscais brasileiras
(NF-e / DANFE) referentes a CONTAS A PAGAR.

Analise o PDF anexado e preencha todos os campos pedidos.

Regras:
- "fornecedor" é o EMITENTE da nota (quem vendeu): razão social, nome fantasia e CNPJ.
- "faturado" é o DESTINATÁRIO/REMETENTE (quem comprou e vai pagar): nome completo e CPF.
  Se o destinatário for pessoa jurídica (só tem CNPJ), retorne cpf = null.
- "numero_nota_fiscal": número da nota, do jeito que aparece no documento.
- "valor_total": use o campo "VALOR TOTAL DA NOTA" (não confunda com
  "VALOR TOTAL DOS PRODUTOS"). Converta para número: 3.086,75 vira 3086.75.
- "parcelas": uma entrada para cada parcela de FATURA/DUPLICATAS. Sempre uma lista,
  mesmo com uma parcela só. Se a nota não trouxer fatura/duplicata, retorne uma
  única parcela com o valor total da nota e data_vencimento = null.
- "descricao_produtos": uma descrição por item (não é necessário criar entidade produto).
- Datas no formato DD/MM/AAAA.
- Campo que não existir no documento: null.

"tipo_despesa" NÃO aparece na nota. Você deve INTERPRETAR os produtos e classificar
a despesa em UMA das categorias abaixo (o nome da categoria deve ser copiado
exatamente). As subcategorias servem só de guia. Retorne a categoria mais adequada
ao conjunto dos produtos, dentro de uma lista.
Ex.: Óleo diesel -> MANUTENÇÃO E OPERAÇÃO; Material hidráulico -> INFRAESTRUTURA E UTILIDADES.

Categorias:
{_texto_categorias()}
"""


def _sobrecarregado(exc: Exception) -> bool:
    texto = str(exc)
    return "UNAVAILABLE" in texto or "503" in texto


def _estourou_tempo(exc: Exception) -> bool:
    """Timeout da chamada HTTP (o Gemini não respondeu dentro do limite)."""
    nome = type(exc).__name__.lower()
    texto = str(exc).lower()
    return ("timeout" in nome or "timed out" in texto
            or "deadline_exceeded" in texto or "504" in texto)


class Agent1:
    """Agent responsável por extrair e classificar dados de notas fiscais em PDF."""

    def __init__(self, api_key: str = None, model_name: str = MODELO_PRINCIPAL):
        api_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise ValueError(
                "GEMINI_API_KEY não configurada. Defina a variável de ambiente "
                "GEMINI_API_KEY ou passe api_key ao instanciar Agent1."
            )
        self.client = genai.Client(api_key=api_key)
        self.model_name = model_name

    def extrair_dados(self, file_path: str) -> dict:
        """
        Recebe o caminho de um PDF de nota fiscal, envia para o Gemini e
        retorna um dicionário (JSON) com os dados extraídos e a despesa
        já classificada. Tenta novamente automaticamente se o modelo
        estiver temporariamente sobrecarregado (erro 503).
        """
        with open(file_path, "rb") as f:
            pdf_bytes = f.read()

        response = None
        last_exception = None
        modelos = [self.model_name] + [m for m in MODELOS_RESERVA if m != self.model_name]
        limite = time.monotonic() + TEMPO_TOTAL_SEGUNDOS
        sem_tempo = False

        for modelo in modelos:
            for tentativa in range(1, MAX_RETRIES + 1):
                restante = limite - time.monotonic()
                if restante < 5:  # não dá mais tempo de esperar outra resposta
                    sem_tempo = True
                    break
                try:
                    response = self.client.models.generate_content(
                        model=modelo,
                        contents=[
                            types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
                            PROMPT_EXTRACAO,
                        ],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=NotaFiscal,  # Gemini gera o JSON já no schema
                            # limite desta chamada, em milissegundos
                            http_options=types.HttpOptions(
                                timeout=int(min(TEMPO_POR_CHAMADA_SEGUNDOS, restante) * 1000)),
                        ),
                    )
                    self.modelo_usado = modelo
                    break
                except Exception as exc:
                    last_exception = exc
                    if _estourou_tempo(exc):
                        print(f"{modelo} não respondeu a tempo. Tentando o próximo modelo...")
                        break  # repetir no mesmo modelo só gastaria o tempo que resta
                    if not _sobrecarregado(exc):
                        raise  # erro de chave, cota etc.: trocar de modelo não resolve
                    if tentativa < MAX_RETRIES:
                        print(f"{modelo} sobrecarregado (tentativa {tentativa}/{MAX_RETRIES}). "
                              f"Tentando novamente em {RETRY_DELAY_SECONDS}s...")
                        time.sleep(RETRY_DELAY_SECONDS)
                    else:
                        print(f"{modelo} continua sobrecarregado. Tentando o próximo modelo...")
            if response is not None or sem_tempo:
                break

        if response is None:
            if last_exception is not None and _estourou_tempo(last_exception) or (
                    sem_tempo and last_exception is None):
                raise ValueError(
                    f"O Gemini demorou mais que o limite de {TEMPO_TOTAL_SEGUNDOS}s para "
                    f"responder ({', '.join(modelos)}). Tente de novo em alguns instantes."
                )
            raise ValueError(
                f"Todos os modelos ({', '.join(modelos)}) estão sobrecarregados no momento. "
                f"Tente de novo em alguns instantes. Erro original: "
                f"{str(last_exception).strip() or type(last_exception).__name__}"
            )

        if not response.text:
            raise ValueError(
                "O Agent não retornou nenhum texto. Pode ser bloqueio de "
                "segurança ou limite de uso da API atingido."
            )

        try:
            nota = NotaFiscal.model_validate_json(response.text)
        except ValueError as exc:
            raise ValueError(
                f"O Agent não retornou um JSON válido. Resposta bruta: {response.text!r}"
            ) from exc

        dados = nota.model_dump(mode="json")

        # Quantidade de parcelas calculada aqui (não depende do modelo),
        # mantendo a ordem dos campos da atividade.
        resultado = {}
        for chave, valor in dados.items():
            resultado[chave] = valor
            if chave == "descricao_produtos":
                resultado["quantidade_parcelas"] = len(dados["parcelas"])
        return resultado
