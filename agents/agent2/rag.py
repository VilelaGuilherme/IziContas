# agents/agent2/rag.py
#
# 3ª etapa: Consulta com RAG (Retrieval-Augmented Generation).
#
#   Pergunta do usuário
#        │
#        ▼
#   1) RECUPERAÇÃO (Retrieval) ── escolhe os registros do banco mais ligados à pergunta
#        • RAG SIMPLES ......: busca por PALAVRAS-CHAVE (termos em comum, peso TF-IDF)
#        • RAG EMBEDDINGS ...: busca SEMÂNTICA (vetores do Gemini + similaridade do cosseno)
#        │
#        ▼
#   2) AUMENTO (Augmented) ── monta o prompt: resumo do banco + registros recuperados
#        │
#        ▼
#   3) GERAÇÃO (Generation) ── o Gemini escreve a resposta usando só esse contexto
import json
import math
import os
import re
import time
import unicodedata
from collections import Counter
from datetime import date

from google import genai
from google.genai import types
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from agents.agent1.manipulacao_dados import (MODELO_PRINCIPAL, MODELOS_RESERVA,
                                             _estourou_tempo, _sobrecarregado)
from database import RagEmbedding, fmt_data

from .base_conhecimento import montar_documentos

MODO_SIMPLES = "simples"
MODO_SEMANTICO = "semantico"

TOP_K = int(os.environ.get("RAG_TOP_K", "8"))  # quantos registros vão para o LLM

# Embeddings: gemini-embedding-001 aceita task_type (documento x pergunta).
# Se a conta não tiver esse modelo, tenta o próximo da lista.
MODELO_EMBEDDING = os.environ.get("GEMINI_EMBED_MODEL", "gemini-embedding-001")
MODELOS_EMBEDDING_RESERVA = ["gemini-embedding-2"]
DIMENSAO_EMBEDDING = 768      # vetor menor = menos espaço no banco, quase sem perda
# O plano gratuito do Gemini conta CADA TEXTO como uma requisição (limite de ~100 por
# minuto). Por isso os registros são convertidos em lotes menores, cada lote é salvo no
# banco assim que fica pronto e, se o limite do minuto estourar, o sistema espera e continua.
LOTE_EMBEDDING = int(os.environ.get("RAG_LOTE_EMBEDDING", "80"))
ESPERA_LIMITE_SEGUNDOS = 62   # o limite é "por minuto": esperar 1 minuto libera a cota

TEMPO_TOTAL_SEGUNDOS = int(os.environ.get("RAG_TEMPO_TOTAL", "150"))  # gunicorn corta em 180
TEMPO_POR_CHAMADA_SEGUNDOS = 60

# Palavras que não ajudam a achar registro (ficam fora da busca simples)
STOPWORDS = set("""
a o as os um uma uns umas de da do das dos d em na no nas nos num numa por pela pelo
pelas pelos para pra pro com sem sob sobre entre ate apos e ou mas que qual quais quem
quanto quanta quantos quantas como onde quando porque pq se ja nao sim mais menos muito
muita muitos muitas meu minha meus minhas seu sua seus suas nosso nossa ele ela eles
elas eu voce voces nos isso isto esse essa esses essas este esta estes estas aquele
aquela aqui la ai foi foram ser sao era tem tinha tenho ter ha houve teve esta estao
estava fica ficou me te lhe dele dela deles delas ao aos the tudo todo toda todos todas
cada algum alguma alguns algumas qualquer existe existem possui possuem
mostre mostrar liste listar listagem diga dizer informe informar fale falar quero
queria gostaria saber ver veja favor por-favor poderia pode podem
banco dados registro registros sistema valor valores total
""".split())


# ---------------------------------------------------------------- texto
def normalizar(texto: str) -> str:
    """minúsculas e sem acento: 'Manutenção' -> 'manutencao'."""
    sem_acento = unicodedata.normalize("NFKD", str(texto or ""))
    sem_acento = "".join(c for c in sem_acento if not unicodedata.combining(c))
    return sem_acento.lower()


def _radical(termo: str) -> str:
    """'Radical' simples para casar singular/plural: tira o plural e corta em 6 letras.
    combustiveis/combustivel -> combus ; filtros/filtro -> filtro ; pecas/peca -> peca."""
    if len(termo) < 4 or termo.isdigit():
        return termo
    for fim, troca in (("oes", "ao"), ("aes", "ao"), ("eis", "el"), ("ais", "al"), ("ns", "m")):
        if termo.endswith(fim):
            termo = termo[:-len(fim)] + troca
            break
    else:
        if termo.endswith("es") and len(termo) > 4 and termo[-3] in "rzs":
            termo = termo[:-2]          # fornecedores -> fornecedor
        elif termo.endswith("s"):
            termo = termo[:-1]          # notas -> nota
    return termo[:6]


def tokens(texto: str) -> list:
    """Palavras úteis do texto, sem acento e sem stopwords. Números com pontuação
    (CNPJ, CPF) também entram só com os dígitos: 12.345.678/0001-99 -> 12345678000199."""
    base = normalizar(texto)
    lista = [t for t in re.findall(r"[a-z0-9]+", base)
             if t not in STOPWORDS and (len(t) > 1 or t.isdigit())]
    for numero in re.findall(r"\d[\d./-]{6,}\d", base):
        digitos = re.sub(r"\D", "", numero)
        if len(digitos) >= 8:
            lista.append(digitos)
    return lista


# ---------------------------------------------------------------- RAG SIMPLES
def busca_simples(pergunta: str, documentos: list, k: int = TOP_K):
    """Busca por palavras-chave. Pontua cada registro pelos termos da pergunta que
    aparecem nele; termos raros (ex.: um CNPJ, 'diesel') valem mais que termos comuns
    (peso IDF). Não usa IA: é comparação de texto."""
    termos = list(dict.fromkeys(_radical(t) for t in tokens(pergunta)))
    if not termos or not documentos:
        return [], termos

    radicais_doc = [Counter(_radical(t) for t in tokens(d["texto_indice"])) for d in documentos]
    n = len(documentos)
    df = {t: sum(1 for r in radicais_doc if t in r) for t in termos}
    idf = {t: math.log(1 + n / df[t]) if df[t] else 0.0 for t in termos}

    pontuados = []
    for doc, radicais in zip(documentos, radicais_doc):
        encontrados = [t for t in termos if t in radicais]
        if not encontrados:
            continue
        # IDF de cada termo encontrado + um pouco pela repetição (log da frequência)
        score = sum(idf[t] * (1 + math.log(radicais[t])) for t in encontrados)
        pontuados.append((score, encontrados, doc))

    pontuados.sort(key=lambda x: -x[0])
    maximo = pontuados[0][0] if pontuados else 1
    resultado = [dict(doc, score=round(score / maximo, 3), termos_encontrados=enc)
                 for score, enc, doc in pontuados[:k]]
    return resultado, termos


# ---------------------------------------------------------------- RAG EMBEDDINGS
def cosseno(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class LimiteGemini(ValueError):
    """Cota da chave do Gemini estourada (erro 429 RESOURCE_EXHAUSTED)."""


def _cota_excedida(exc) -> bool:
    texto = str(exc)
    return "RESOURCE_EXHAUSTED" in texto or "429" in texto


def _cota_por_minuto(exc) -> bool:
    texto = str(exc).lower()
    return "per minute" in texto or "perminute" in texto


def _mensagem_cota(exc) -> str:
    if _cota_por_minuto(exc):
        return ("Limite por minuto do plano gratuito do Gemini atingido. "
                "Aguarde 1 minuto e pergunte de novo.")
    return ("A cota diária desta chave do Gemini acabou (plano gratuito). Use outra chave "
            "ou tente de novo amanhã. Detalhe: " + str(exc).strip()[:200])


class _Prazo:
    """Controla o tempo total da consulta (precisa acabar antes do timeout do gunicorn)."""

    def __init__(self, segundos):
        self.limite = time.monotonic() + segundos

    def restante(self):
        return self.limite - time.monotonic()

    def timeout_ms(self):
        restante = self.restante()
        if restante < 5:
            raise ValueError("A consulta passou do tempo limite. Tente de novo em instantes.")
        return int(min(TEMPO_POR_CHAMADA_SEGUNDOS, restante) * 1000)


class Agent2:
    """Agent de consulta: responde perguntas sobre o banco do IZI Contas usando RAG."""

    def __init__(self, api_key: str = None, model_name: str = MODELO_PRINCIPAL):
        api_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("Informe a chave da API do Gemini.")
        self.client = genai.Client(api_key=api_key)
        self.model_name = model_name
        self.modelo_usado = None
        self.modelo_embedding_usado = None

    # ------------------------------------------------ chamadas com reserva
    def _com_reserva(self, modelos, chamada, prazo):
        """Executa chamada(modelo, timeout_ms) tentando o próximo modelo se o atual
        estiver sobrecarregado (503), sem resposta, ou não existir para a chave.
        Se estourar o limite POR MINUTO (429), espera 1 minuto e tenta de novo (uma vez)."""
        ultimo = None
        for modelo in modelos:
            tentativas, esperou = 0, False
            while True:
                tentativas += 1
                try:
                    return modelo, chamada(modelo, prazo.timeout_ms())
                except Exception as exc:
                    ultimo = exc
                    texto = str(exc)
                    if _cota_excedida(exc):
                        if (_cota_por_minuto(exc) and not esperou
                                and prazo.restante() > ESPERA_LIMITE_SEGUNDOS + 20):
                            esperou = True
                            print(f"{modelo}: limite por minuto atingido; "
                                  f"aguardando {ESPERA_LIMITE_SEGUNDOS}s...")
                            time.sleep(ESPERA_LIMITE_SEGUNDOS)
                            continue
                        raise LimiteGemini(_mensagem_cota(exc)) from exc
                    nao_existe = "NOT_FOUND" in texto or "404" in texto
                    if nao_existe or _estourou_tempo(exc):
                        break                     # vai para o próximo modelo
                    if not _sobrecarregado(exc):
                        raise                     # chave inválida etc.
                    if tentativas < 2 and prazo.restante() > 15:
                        time.sleep(2)
                        continue
                    break
        raise ValueError(
            f"Os modelos ({', '.join(modelos)}) não responderam agora. Tente de novo em "
            f"instantes. Erro original: {str(ultimo).strip() or type(ultimo).__name__}")

    def _embed(self, textos, tarefa, prazo):
        """Converte textos em vetores. tarefa: RETRIEVAL_DOCUMENT (registros do banco)
        ou RETRIEVAL_QUERY (a pergunta)."""
        modelos = [self.modelo_embedding_usado] if self.modelo_embedding_usado else \
            [MODELO_EMBEDDING] + [m for m in MODELOS_EMBEDDING_RESERVA if m != MODELO_EMBEDDING]

        def chamada(modelo, timeout_ms):
            vetores = []
            for i in range(0, len(textos), LOTE_EMBEDDING):   # normalmente 1 lote só
                lote = textos[i:i + LOTE_EMBEDDING]
                if modelo == "gemini-embedding-001":
                    config = types.EmbedContentConfig(
                        task_type=tarefa, output_dimensionality=DIMENSAO_EMBEDDING,
                        http_options=types.HttpOptions(timeout=timeout_ms))
                else:
                    # modelos novos não usam task_type: a tarefa vai escrita no texto
                    prefixo = ("task: search result | query: " if tarefa == "RETRIEVAL_QUERY"
                               else "title: none | text: ")
                    lote = [prefixo + t for t in lote]
                    config = types.EmbedContentConfig(
                        output_dimensionality=DIMENSAO_EMBEDDING,
                        http_options=types.HttpOptions(timeout=timeout_ms))
                resp = self.client.models.embed_content(model=modelo, contents=lote, config=config)
                vetores.extend(list(e.values) for e in resp.embeddings)
            return vetores

        modelo, vetores = self._com_reserva(modelos, chamada, prazo)
        self.modelo_embedding_usado = modelo
        return vetores

    def _vetores_documentos(self, db, documentos, prazo):
        """Vetor de cada registro. Usa os já guardados na tabela rag_embeddings e só
        pede ao Gemini os registros novos ou alterados (hash diferente)."""
        modelo = MODELO_EMBEDDING
        guardados = {r.chave: r for r in db.scalars(
            select(RagEmbedding).where(RagEmbedding.modelo == modelo))}
        vetores, faltando = {}, []
        for d in documentos:
            r = guardados.get(d["chave"])
            if r and r.hash_texto == d["hash"]:
                vetores[d["chave"]] = json.loads(r.vetor)
            else:
                faltando.append(d)

        if not faltando:
            # tudo veio do banco: a pergunta precisa usar o MESMO modelo dos vetores
            self.modelo_embedding_usado = modelo
            return vetores, 0

        total, ja_prontos, novos = len(documentos), len(vetores), 0
        for i in range(0, len(faltando), LOTE_EMBEDDING):
            lote = faltando[i:i + LOTE_EMBEDDING]
            try:
                calculados = self._embed([d["texto_indice"] for d in lote],
                                         "RETRIEVAL_DOCUMENT", prazo)
            except LimiteGemini as exc:
                feitos = ja_prontos + novos
                if feitos and _cota_por_minuto(exc.__cause__ or exc):
                    raise LimiteGemini(
                        f"Limite por minuto do plano gratuito do Gemini atingido enquanto o "
                        f"banco era indexado: {feitos} de {total} registros já foram convertidos "
                        f"e salvos. Aguarde 1 minuto e pergunte de novo; a indexação continua "
                        f"de onde parou.") from exc
                raise

            if self.modelo_embedding_usado != modelo:
                # caiu no modelo reserva: vetores de modelos diferentes não se comparam.
                # Refaz tudo com o modelo reserva, sem guardar (só nesta pergunta).
                textos = [d["texto_indice"] for d in documentos]
                todos = self._embed(textos, "RETRIEVAL_DOCUMENT", prazo)
                return {d["chave"]: v for d, v in zip(documentos, todos)}, len(todos)

            for d, vetor in zip(lote, calculados):
                vetores[d["chave"]] = vetor
                r = guardados.get(d["chave"])
                if r:
                    r.hash_texto, r.vetor = d["hash"], json.dumps(vetor)
                else:
                    db.add(RagEmbedding(chave=d["chave"], modelo=modelo,
                                        hash_texto=d["hash"], vetor=json.dumps(vetor)))
            try:
                db.commit()               # salva este lote: um erro depois não perde o feito
            except IntegrityError:        # outro pedido gravou o mesmo registro ao mesmo tempo
                db.rollback()
                guardados = {r.chave: r for r in db.scalars(
                    select(RagEmbedding).where(RagEmbedding.modelo == modelo))}
            novos += len(calculados)
        return vetores, novos

    def busca_semantica(self, db, pergunta, documentos, k=TOP_K, prazo=None):
        """Busca por SIGNIFICADO: pergunta e registros viram vetores; os registros com
        maior similaridade do cosseno com a pergunta são os recuperados. Acha, por
        exemplo, 'óleo diesel' quando a pergunta fala em 'combustível'."""
        prazo = prazo or _Prazo(TEMPO_TOTAL_SEGUNDOS)
        if not documentos:
            return [], {"vetores_novos": 0}
        vetores, novos = self._vetores_documentos(db, documentos, prazo)
        consulta = self._embed([pergunta], "RETRIEVAL_QUERY", prazo)[0]
        pontuados = sorted(((cosseno(consulta, vetores[d["chave"]]), d) for d in documentos
                            if d["chave"] in vetores), key=lambda x: -x[0])
        resultado = [dict(d, score=round(s, 4)) for s, d in pontuados[:k]]
        return resultado, {"vetores_novos": novos, "vetores_total": len(vetores),
                           "modelo_embedding": self.modelo_embedding_usado}

    # ------------------------------------------------ geração
    def gerar_resposta(self, pergunta, resumo, recuperados, modo, prazo):
        contexto = "\n".join(f"[{i}] ({d['tipo']}) {d['texto']}"
                             for i, d in enumerate(recuperados, start=1))
        metodo = ("busca por palavras-chave" if modo == MODO_SIMPLES
                  else "busca semântica por embeddings")
        prompt = (
            f"Data de hoje: {fmt_data(date.today())}.\n\n"
            f"{resumo}\n\n"
            f"REGISTROS RECUPERADOS DO BANCO ({metodo}, do mais para o menos relevante):\n"
            f"{contexto or '(nenhum registro foi recuperado para esta pergunta)'}\n\n"
            f"PERGUNTA DO USUÁRIO: {pergunta}"
        )

        def chamada(modelo, timeout_ms):
            return self.client.models.generate_content(
                model=modelo, contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=INSTRUCAO_SISTEMA,
                    temperature=0.2,
                    http_options=types.HttpOptions(timeout=timeout_ms)))

        modelos = [self.model_name] + [m for m in MODELOS_RESERVA if m != self.model_name]
        self.modelo_usado, resp = self._com_reserva(modelos, chamada, prazo)
        if not resp.text:
            raise ValueError("O Gemini não devolveu texto (bloqueio de segurança ou limite de uso).")
        return resp.text.strip()

    # ------------------------------------------------ fluxo completo
    def responder(self, db, pergunta: str, modo: str = MODO_SIMPLES) -> dict:
        inicio = time.monotonic()
        prazo = _Prazo(TEMPO_TOTAL_SEGUNDOS)
        documentos, resumo = montar_documentos(db)

        extra = {}
        t0 = time.monotonic()
        if modo == MODO_SEMANTICO:
            recuperados, extra = self.busca_semantica(db, pergunta, documentos, prazo=prazo)
        else:
            recuperados, termos = busca_simples(pergunta, documentos)
            extra = {"termos_busca": termos}
        tempo_busca = time.monotonic() - t0

        resposta = self.gerar_resposta(pergunta, resumo, recuperados, modo, prazo)
        return {
            "modo": modo,
            "pergunta": pergunta,
            "resposta": resposta,
            "modelo": self.modelo_usado,
            "documentos_na_base": len(documentos),
            "recuperados": [{"chave": d["chave"], "tipo": d["tipo"], "titulo": d["titulo"],
                             "texto": d["texto"], "score": d["score"],
                             "termos_encontrados": d.get("termos_encontrados")}
                            for d in recuperados],
            "tempo_busca_ms": int(tempo_busca * 1000),
            "tempo_total_ms": int((time.monotonic() - inicio) * 1000),
            **extra,
        }


INSTRUCAO_SISTEMA = """
Você é o assistente financeiro do sistema IZI Contas (contas a pagar de uma empresa
agrícola). Responda em português do Brasil, de forma clara e elaborada, usando SOMENTE
as informações do RESUMO GERAL e dos REGISTROS RECUPERADOS enviados na mensagem.

Regras:
- Não invente fornecedores, notas, valores ou datas. Se a informação não estiver no
  contexto, diga que não encontrou esse dado no banco e sugira como reformular.
- Para totais gerais, por despesa, por fornecedor ou por mês, prefira os números do
  RESUMO GERAL (já calculados pelo sistema). Se precisar somar registros, mostre a conta.
- Valores em reais no formato R$ 1.234,56; datas no formato DD/MM/AAAA.
- Cite de onde veio a informação: nº da nota fiscal, fornecedor e o ID do movimento.
- Registros INATIVOS foram excluídos logicamente: só mencione se a pergunta for sobre eles.
- Use parágrafos curtos e, quando ajudar, listas com "- " e **negrito** em valores-chave.
- Termine com uma frase curta de conclusão ou observação útil (ex.: vencimentos próximos).
""".strip()
