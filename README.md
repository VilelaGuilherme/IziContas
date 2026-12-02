# IZI Contas — Agent1 (Extração de Nota Fiscal via Gemini)

Implementação da 1ª etapa da atividade: um Agent que recebe uma nota fiscal
em PDF, extrai os dados estruturados e classifica automaticamente o tipo de
despesa, devolvendo tudo em JSON.

## Estrutura

```
izi_contas_agent/
├── agents/
│   └── agent1/
│       ├── __init__.py            # exporta a classe Agent1
│       ├── manipulacao_dados.py   # Agent1: schema do JSON, categorias de despesa, prompt e chamada ao Gemini
│       └── consulta_dados.py      # reservado para próxima etapa
├── templates/
│   └── index.html                 # interface web (upload + botão + abas Formatada/JSON)
├── main.py                        # servidor Flask
└── requirements.txt
```

## Passo a passo

### 1. Instalar as dependências

```bash
pip install -r requirements.txt
```

### 2. Obter uma chave de API do Gemini

1. Acesse https://aistudio.google.com/app/apikey
2. Crie uma API key gratuita (não precisa de cartão de crédito no free tier)

### 3. Chave da API

A chave pode ser **informada direto na tela** (campo "Chave da API do Gemini"): ela
é enviada só na hora da extração, não é gravada nem aparece em erros. Se preferir
uma chave fixa no servidor, defina a variável `GEMINI_API_KEY` (a chave da tela,
quando preenchida, tem prioridade):

```bash
# Linux / macOS
export GEMINI_API_KEY="sua-chave-aqui"

# Windows (PowerShell)
$env:GEMINI_API_KEY="sua-chave-aqui"
```

### 4. Rodar o servidor

```bash
python main.py
```

Acesse http://localhost:5000 no navegador, escolha o PDF da nota fiscal e clique
em "Extrair Dados". Os dados aparecem na aba "JSON" (com botões Copiar e Baixar JSON)
e na aba "Visualização Formatada".

## Testando sem interface (linha de comando)

```python
from agents.agent1 import Agent1

agent1 = Agent1()
dados = agent1.extrair_dados("caminho/para/nota.pdf")
print(dados)
```

## Sobre a classificação de despesa

O campo `tipo_despesa` não existe na nota fiscal — é inferido pelo Gemini a
partir da descrição dos produtos (ex: "Óleo Diesel" → MANUTENÇÃO E OPERAÇÃO).
O modelo só pode escolher entre as categorias do enunciado, que ficam no
dicionário `CATEGORIAS_DESPESA` em `agents/agent1/manipulacao_dados.py`. Para
acrescentar uma nova despesa, basta incluir uma linha ali (prompt e schema se
atualizam sozinhos).

O JSON é gerado pelo Gemini já no formato do schema `NotaFiscal` (saída
estruturada), e não como texto livre.

## Formato do JSON retornado

```json
{
  "fornecedor": {
    "razao_social": "string ou null",
    "nome_fantasia": "string ou null",
    "cnpj": "string ou null"
  },
  "faturado": {
    "nome_completo": "string ou null",
    "cpf": "string ou null"
  },
  "numero_nota_fiscal": "string ou null",
  "data_emissao": "DD/MM/AAAA ou null",
  "descricao_produtos": ["string", "..."],
  "quantidade_parcelas": 1,
  "parcelas": [
    {"numero": 1, "valor": 0.0, "data_vencimento": "DD/MM/AAAA ou null"}
  ],
  "valor_total": 0.0,
  "tipo_despesa": ["MANUTENÇÃO E OPERAÇÃO"]
}
```

`quantidade_parcelas` é calculado pelo código (`len(parcelas)`).
`parcelas` e `tipo_despesa` são sempre listas — hoje só vêm com um item cada
(como pede a 1ª etapa), mas a estrutura já comporta mais de um, sem precisar
mudar o formato depois.

## Hospedagem (exemplo: Render)

1. Suba o projeto para o GitHub (veja abaixo).
2. No Render: **New > Web Service** e conecte o repositório.
3. Build Command: `pip install -r requirements.txt`
4. Start Command: `gunicorn main:app` (tempo limite e threads ficam no `gunicorn.conf.py`, lido automaticamente)
5. Em **Environment**, crie:
   - `GITHUB_REPO` = `seu-usuario/seu-repositorio` (usado pelo card de versionamento)
   - `GEMINI_API_KEY` (opcional: sem ela, cada usuário informa a chave na tela)
   - `GITHUB_TOKEN` (opcional: só para repositório privado ou se o limite da API do GitHub estourar)
6. Coloque o link público da aplicação no relatório/entrega.

## GitHub

```bash
git init
git add .
git commit -m "Primeira versão: extração de nota fiscal com Gemini"
git branch -M main
git remote add origin https://github.com/SEU-USUARIO/SEU-REPOSITORIO.git
git push -u origin main
```

Use commits pequenos e com mensagens claras, pois a própria aplicação lista os 10
últimos commits (card **Versionamento (GitHub)**, rota `/versao`) para demonstrar o
histórico sem precisar da apresentação presencial. O `.gitignore` já impede que
`.env`, `uploads/` e `__pycache__/` vão para o repositório. **Nunca** faça commit da
chave da API.

## Modelo e erro 503 (sobrecarga)

O modelo principal é `gemini-3.8-flash` (pode ser trocado pela variável `GEMINI_MODEL`).
Se ele responder 503 (alta demanda), o código tenta de novo e depois passa
automaticamente para `gemini-3.5-flash-lite`. Erros de chave ou cota não trocam de
modelo. A lista de reserva fica em `MODELOS_RESERVA`, em `agents/agent1/manipulacao_dados.py`.

## Código da última atualização (GitHub)

O código do último commit aparece no topo da tela principal ("Última atualização no
GitHub"), com um selo que indica se a versão que está no ar é a mais recente. No Render o
commit em execução vem da variável `RENDER_GIT_COMMIT` (automática), e `GITHUB_REPO` é
opcional (o Render também informa o repositório em `RENDER_GIT_REPO_SLUG`). Se a API do
GitHub estiver indisponível, a tela mostra ao menos o commit que está rodando.

## Banco de dados (2ª etapa)

Depois de extrair a nota, a tela consulta o banco e mostra se **FORNECEDOR**, **FATURADO** e
**DESPESA** existem (`EXISTE – ID: n` ou `NÃO EXISTE`). O botão **Lançar registro** cria o que
faltar e grava o movimento A PAGAR com a(s) parcela(s), tudo em uma transação. Em
**Cadastros** dá para buscar, editar, inativar e reativar os registros.

Tabelas (`database.py`): `pessoas` (tipo CLIENTE-FORNECEDOR ou FATURADO), `classificacao`
(tipo DESPESA ou RECEITA), `movimento_contas` (tipo APAGAR), `parcela_contas` (identificação
ÚNICA, 1/3, 2/3...) e `movimento_classificacao` (um movimento pode ter várias despesas).
As tabelas são criadas sozinhas no primeiro acesso.

Regras de negócio implementadas:
- cadastros **não são excluídos**: "Excluir" só muda o status para INATIVO, e é possível REATIVAR;
- no cadastro novo o status é sempre ATIVO; na edição o status não muda;
- cadastro INATIVO não pode ser usado em um lançamento até ser reativado;
- uma nota pode ter uma ou mais despesas e uma ou mais parcelas;
- nota já lançada para o mesmo fornecedor gera um aviso (não bloqueia);
- TODOS carrega só os ATIVOS; a BUSCA aceita vários termos e inclui os INATIVOS.

### Qual banco usar
- Sem `DATABASE_URL`: usa SQLite local (`izi_contas.db`). Bom para testar no computador.
  No Render gratuito o disco é apagado a cada reinício, então os dados se perdem.
- Com `DATABASE_URL`: usa o PostgreSQL informado (o Render fornece a URL).

### PostgreSQL no Render
1. Dashboard > **New > PostgreSQL**, plano **Free**, mesma região do web service.
2. Quando estiver pronto, copie a **Internal Database URL**.
3. No web service > **Environment** > crie `DATABASE_URL` com essa URL e salve.
4. Faça o deploy. As tabelas são criadas no primeiro acesso.

Rodando no computador: `pip install -r requirements.txt` e `python main.py`.

## Consulta com RAG (3ª etapa)

Tela **Consulta IA (RAG)** (menu no topo, rota `/consulta`): o usuário digita uma pergunta
sobre o banco e recebe uma resposta elaborada pelo Gemini. Há dois tipos de busca e a opção
**Comparar os dois**, que mostra as respostas lado a lado (bom para o print da entrega).

Código em `agents/agent2/`:
- `base_conhecimento.py`: lê o banco e transforma cada conta a pagar, fornecedor, faturado e
  classificação em um "documento" de texto. Também monta um **RESUMO GERAL** com totais
  (por despesa, por fornecedor, por mês, parcelas vencidas e a vencer) calculados pelo código,
  para o LLM não errar soma.
- `rag.py` (`Agent2`):
  1. **Recuperação**
     - **RAG Simples**: busca por palavras-chave. Tira acentos e palavras vazias, casa
       singular/plural e dá mais peso a termos raros (TF-IDF). CNPJ/CPF podem ser digitados
       com ou sem pontuação.
     - **RAG Embeddings (semântico)**: cada documento vira um vetor (`gemini-embedding-001`,
       768 dimensões) e a pergunta também; os registros com maior **similaridade do cosseno**
       são recuperados. Acha "óleo diesel" quando a pergunta fala em "combustível".
       Os vetores ficam guardados na tabela `rag_embeddings` e só são refeitos quando o
       registro muda (hash do texto), então as próximas perguntas são rápidas.
  2. **Aumento**: o prompt leva o resumo geral + os registros recuperados (top 8).
  3. **Geração**: o Gemini responde em português usando só esse contexto, citando nota,
     fornecedor e ID do movimento. Se o modelo estiver sobrecarregado, usa o modelo reserva.

A tela mostra a resposta, o modelo usado, o tempo e os **registros recuperados** com a nota
(relevância na busca simples, similaridade na semântica), ou seja, o contexto enviado ao LLM.

Rota: `POST /api/rag` com `{"pergunta": "...", "modo": "simples" | "semantico"}` e a chave no
cabeçalho `X-Gemini-Key` (ou `GEMINI_API_KEY` no servidor).

Variáveis opcionais: `GEMINI_EMBED_MODEL` (padrão `gemini-embedding-001`; reserva
`gemini-embedding-2`), `RAG_TOP_K` (padrão 8), `RAG_TEMPO_TOTAL` (padrão 100 s).

Perguntas boas para testar a diferença entre as buscas:
- "Quanto foi gasto com manutenção e operação?" (as duas acham)
- "Quanto gastei com combustível para as máquinas?" (a semântica acha as notas de diesel;
  a simples depende de a palavra aparecer no registro)
- "Quais parcelas vencem nos próximos 30 dias?"
- "Notas do fornecedor de CNPJ 12345678000199"
