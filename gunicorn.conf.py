# gunicorn.conf.py
#
# O gunicorn lê este arquivo sozinho (ele fica na pasta de onde o servidor é iniciado).
# Assim a configuração vale no Render mesmo que o "Start Command" do painel seja
# apenas "gunicorn main:app" -- o Render usa o Start Command do painel, não o Procfile.
import os

bind = "0.0.0.0:" + os.environ.get("PORT", "10000")

# Um processo só: o freio de tentativas de login e o cache de commits ficam na memória.
workers = 1

# Com threads, um pedido demorado (a chamada ao Gemini) não derruba o processo nem
# trava as outras telas enquanto a extração roda.
threads = 4

# O padrão do gunicorn é 30 segundos, menos do que o Gemini pode levar para ler um PDF.
# Ao estourar, o gunicorn mata o processo e o Render devolve "502" em vez do JSON.
timeout = 180
graceful_timeout = 30

accesslog = "-"   # pedidos e erros aparecem na aba Logs do Render
errorlog = "-"
