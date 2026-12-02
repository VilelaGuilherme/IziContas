# popular_banco.py
#
# Popula o banco com notas fiscais FICTÍCIAS para testar a consulta com RAG.
# As notas passam pelo mesmo caminho do botão "Lançar registro" (lancar_nota),
# então valem as mesmas regras de negócio: cria fornecedor/faturado/despesa que
# faltar e grava o movimento A PAGAR com as parcelas.
#
#   python popular_banco.py                 -> 100 notas
#   python popular_banco.py 50              -> 50 notas
#
# Usa o mesmo banco do sistema: sem DATABASE_URL grava no SQLite local
# (izi_contas.db); defina DATABASE_URL antes para gravar no PostgreSQL/Neon.
# Rodar de novo não duplica: nota já lançada (mesmo número e fornecedor) é pulada.
import random
import sys
from datetime import date, timedelta

from sqlalchemy import select

from agents.agent1.lancamento_dados import RegraDeNegocio, lancar_nota
from database import MovimentoContas, Pessoa, get_session, info_banco, so_digitos

SEMENTE = 2026          # mesma semente = mesmas notas (rodar de novo não duplica)
INICIO = date(2026, 1, 5)
FIM = date(2026, 12, 20)


# ---------------------------------------------------------------- documentos válidos
def _dv(numeros, pesos):
    resto = sum(n * p for n, p in zip(numeros, pesos)) % 11
    return 0 if resto < 2 else 11 - resto


def gerar_cnpj(rng):
    base = [rng.randint(0, 9) for _ in range(8)] + [0, 0, 0, 1]
    base.append(_dv(base, [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]))
    base.append(_dv(base, [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]))
    d = "".join(map(str, base))
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"


def gerar_cpf(rng):
    base = [rng.randint(0, 9) for _ in range(9)]
    base.append(_dv(base, range(10, 1, -1)))
    base.append(_dv(base, range(11, 1, -1)))
    d = "".join(map(str, base))
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"


# ---------------------------------------------------------------- dados fictícios
# (razão social, nome fantasia, categoria, [(produto, valor mínimo, valor máximo)])
FORNECEDORES = [
    ("COMERCIAL DE COMBUSTIVEIS CERRADO LTDA", "POSTO CERRADO", "MANUTENÇÃO E OPERAÇÃO",
     [("ÓLEO DIESEL S10", 1800, 9500), ("ARLA 32", 150, 700), ("GASOLINA COMUM", 300, 1500)]),
    ("LUBRIFICANTES VALE VERDE LTDA", "LUBRIVALE", "MANUTENÇÃO E OPERAÇÃO",
     [("ÓLEO LUBRIFICANTE 15W40", 400, 2200), ("GRAXA DE LÍTIO", 120, 600),
      ("ÓLEO HIDRÁULICO 68", 500, 2600)]),
    ("PECAS E TRATORES PLANALTO LTDA", "PLANALTO PEÇAS", "MANUTENÇÃO E OPERAÇÃO",
     [("FILTRO DE AR", 120, 650), ("FILTRO DE ÓLEO", 80, 380), ("CORREIA DENTADA", 150, 900),
      ("ROLAMENTO", 90, 700), ("PARAFUSOS E PORCAS SORTIDOS", 40, 300)]),
    ("PNEUS AGRICOLAS DO OESTE LTDA", "OESTE PNEUS", "MANUTENÇÃO E OPERAÇÃO",
     [("PNEU AGRÍCOLA 18.4-34", 2800, 7800), ("CÂMARA DE AR", 200, 600)]),
    ("OFICINA MECANICA SAO JORGE LTDA", "MECÂNICA SÃO JORGE", "MANUTENÇÃO E OPERAÇÃO",
     [("SERVIÇO DE MANUTENÇÃO EM COLHEITADEIRA", 1500, 8500),
      ("REVISÃO DE TRATOR", 900, 4200)]),
    ("SEMENTES BOA COLHEITA LTDA", "BOA COLHEITA", "INSUMOS AGRÍCOLAS",
     [("SEMENTE DE SOJA", 6000, 38000), ("SEMENTE DE MILHO", 5000, 30000)]),
    ("FERTILIZANTES TERRA FORTE S.A.", "TERRA FORTE", "INSUMOS AGRÍCOLAS",
     [("FERTILIZANTE NPK 04-14-08", 7000, 42000), ("UREIA 45%", 4000, 21000),
      ("CLORETO DE POTÁSSIO", 3500, 19000)]),
    ("AGROQUIMICA HORIZONTE LTDA", "HORIZONTE AGRO", "INSUMOS AGRÍCOLAS",
     [("HERBICIDA GLIFOSATO", 2500, 16000), ("FUNGICIDA", 1800, 12000),
      ("INSETICIDA", 1500, 9000)]),
    ("CALCARIO E CORRETIVOS GOIAS LTDA", "CALGOIÁS", "INSUMOS AGRÍCOLAS",
     [("CALCÁRIO DOLOMÍTICO", 3000, 15000), ("GESSO AGRÍCOLA", 2000, 9000)]),
    ("TRANSPORTADORA RODOGRAOS LTDA", "RODOGRÃOS", "SERVIÇOS OPERACIONAIS",
     [("FRETE DE GRÃOS", 2500, 14000), ("FRETE DE INSUMOS", 800, 4500)]),
    ("ARMAZENS GERAIS SUDOESTE LTDA", "ARMAZÉM SUDOESTE", "SERVIÇOS OPERACIONAIS",
     [("SECAGEM DE GRÃOS", 1500, 9000), ("ARMAZENAGEM DE SOJA", 2000, 11000)]),
    ("AEROAGRICOLA CEU AZUL LTDA", "CÉU AZUL", "SERVIÇOS OPERACIONAIS",
     [("PULVERIZAÇÃO AÉREA", 4000, 18000)]),
    ("ELETRICA E HIDRAULICA RIO CLARO LTDA", "RIO CLARO MATERIAIS", "INFRAESTRUTURA E UTILIDADES",
     [("TUBO PVC 100MM", 200, 1500), ("CABO ELÉTRICO 10MM", 400, 2800),
      ("CIMENTO CP II 50KG", 300, 2200)]),
    ("COMPANHIA DE ENERGIA RURAL FICTICIA", "ENERGIA RURAL", "INFRAESTRUTURA E UTILIDADES",
     [("FORNECIMENTO DE ENERGIA ELÉTRICA", 800, 6500)]),
    ("CONTABILIDADE EXATA ASSESSORIA LTDA", "EXATA CONTÁBIL", "ADMINISTRATIVAS",
     [("HONORÁRIOS CONTÁBEIS", 900, 2500)]),
    ("SEGURADORA CAMPO SEGURO S.A.", "CAMPO SEGURO", "SEGUROS E PROTEÇÃO",
     [("SEGURO AGRÍCOLA SAFRA", 3000, 16000), ("SEGURO DE MÁQUINAS", 1500, 7000)]),
]

FATURADOS = ["JOAO PEDRO ALMEIDA", "MARIA APARECIDA SOUZA", "CARLOS EDUARDO FERREIRA"]


def _brl(v):
    return round(v, 2)


def gerar_notas(quantidade=100, semente=SEMENTE):
    rng = random.Random(semente)
    cnpjs = {f[0]: gerar_cnpj(rng) for f in FORNECEDORES}
    cpfs = {n: gerar_cpf(rng) for n in FATURADOS}
    dias = (FIM - INICIO).days
    # datas espalhadas no ano inteiro (ordem crescente, uma por nota)
    datas = sorted(INICIO + timedelta(days=rng.randint(0, dias)) for _ in range(quantidade))

    notas = []
    for i, emissao in enumerate(datas):
        razao, fantasia, categoria, produtos = rng.choice(FORNECEDORES)
        itens = rng.sample(produtos, k=rng.randint(1, min(3, len(produtos))))
        total = _brl(sum(rng.uniform(minimo, maximo) for _, minimo, maximo in itens))

        # notas grandes tendem a ser parceladas (1 a 3 parcelas de 30 em 30 dias)
        qtd = 1 if total < 3000 else rng.choice([1, 2, 2, 3, 3])
        base = _brl(total / qtd)
        parcelas = []
        for n in range(1, qtd + 1):
            valor = base if n < qtd else _brl(total - base * (qtd - 1))  # sobra na última
            venc = emissao + timedelta(days=30 * n)
            parcelas.append({"numero": n, "valor": valor,
                             "data_vencimento": venc.strftime("%d/%m/%Y")})

        faturado = rng.choice(FATURADOS)
        notas.append({
            "fornecedor": {"razao_social": razao, "nome_fantasia": fantasia,
                           "cnpj": cnpjs[razao]},
            "faturado": {"nome_completo": faturado, "cpf": cpfs[faturado]},
            "numero_nota_fiscal": str(10000 + i * 7 + rng.randint(1, 6)),
            "data_emissao": emissao.strftime("%d/%m/%Y"),
            "descricao_produtos": [p for p, _, _ in itens],
            "quantidade_parcelas": qtd,
            "parcelas": parcelas,
            "valor_total": total,
            "tipo_despesa": [categoria],
        })
    return notas


def ja_lancada(db, nota):
    cnpj = so_digitos(nota["fornecedor"]["cnpj"])
    return db.scalar(
        select(MovimentoContas.id).join(Pessoa, MovimentoContas.pessoa_id == Pessoa.id)
        .where(Pessoa.documento == cnpj,
               MovimentoContas.numero_documento == nota["numero_nota_fiscal"])
        .limit(1)) is not None


def main():
    quantidade = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    banco = info_banco()["banco"]
    print(f"Banco: {banco}. Gerando {quantidade} notas fictícias...")

    lancadas = puladas = erros = 0
    for nota in gerar_notas(quantidade):
        with get_session() as db:
            if ja_lancada(db, nota):
                puladas += 1
                continue
            try:
                r = lancar_nota(db, nota)
                lancadas += 1
                print(f"  NF {nota['numero_nota_fiscal']:>6}  {nota['data_emissao']}  "
                      f"{nota['fornecedor']['razao_social'][:38]:<38}  "
                      f"R$ {nota['valor_total']:>10,.2f}  -> movimento {r['movimento_id']}")
            except RegraDeNegocio as exc:
                erros += 1
                print(f"  NF {nota['numero_nota_fiscal']} recusada: {exc}")

    print(f"\nPronto: {lancadas} lançadas, {puladas} já existiam, {erros} recusadas.")


if __name__ == "__main__":
    main()
