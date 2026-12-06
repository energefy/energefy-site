# Energefy site
Static site (index.html). Publish with GitHub Pages: Settings > Pages > Deploy from branch > main / root.
Custom domain: energefy.com (CNAME file included).
Contact form: set FORM_ENDPOINT (Formspree) or CONTACT_EMAIL at the bottom of index.html.

## Gráfico OMIE (automático)
Mostra o preço do dia atual (períodos de 15 min, Portugal e Espanha), com marcador do período atual.
O workflow .github/workflows/update-omie.yml corre 3x por dia (12:30, 15:30 e 22:30 UTC) e executa tools/update_omie.py,
que descarrega o ficheiro público da OMIE e atualiza data/omie.json (hoje e, quando já publicado, amanhã).
O browser escolhe o dia certo pela data de Madrid, por isso à meia-noite passa sozinho para o dia seguinte.
Para testar: separador Actions > "Atualizar preços OMIE" > Run workflow. tools/export_omie.py é opcional e já não é necessário.
