# Torre — assistente de voz local

Tudo roda no PC: reconhecimento de voz (Vosk), fala (Piper, voz pt_BR "faber"), clima e mar (Open-Meteo, grátis).
Não usa IA na nuvem: **não gasta créditos**. A única exceção é o **modo conversa** (opcional, abaixo), que usa a
chave grátis do Gemini, e só quando você liga esse modo.

- **Ícone "Torre"** (Área de trabalho): fica escutando. Diga "Torre, como está o mar?", "Torre, clima",
  "Torre, e-mails", "Torre, que horas são", "Torre, resumo". Só "Torre" → ele diz "Pois não?" e espera 7 s.
  **"Torre, fechar"** (ou "tchau", "desligar", "encerrar", "sair") fecha tudo: escuta, cockpit e música.
  **"Torre, reiniciar"** recarrega a Torre na mesma janela em uns 5 s (a música continua e o cockpit reconecta).
- **Música (YouTube, pelo mpv):** toca só o áudio, com o yt-dlp (`modelos/yt-dlp`) e o mpv.
  "Torre, modo rock" · "Torre, pausa" / "continua" · "Torre, próxima" / "volta" ·
  **"Torre, aumenta"** / **"abaixa"** (ou "sobe", "desce", "mais alto", "abaixa a música") muda o volume em 10.
  **"Torre, boa"** salva a música atual em `musica/boas.json` (as "Boas da Torre"); **"Torre, modo boas"** toca só elas.
  Enquanto a Torre fala, a música abaixa sozinha. Modos novos: em `musica` no config.json (nome → link de playlist).
  **Se o YouTube mudar e a música falhar, a Torre atualiza o yt-dlp sozinha** (`modelos/yt-dlp -U`, ~3 MB do
  GitHub) e toca a mesma lista de novo; avisa no terminal e fala quando estiver livre. Vídeo fora do ar ou privado
  ela só avisa (atualizar não resolve), e tenta no máximo uma atualização a cada 6 h. Os erros do mpv ficam em
  `.mpv-erros.log` (só as linhas de erro, arquivo pequeno). Vale para o mpv aberto depois desta versão: se a música
  já estava tocando de antes, feche ("Torre, fechar") e abra a Torre de novo.
- **Cockpit (HUD):** ao abrir pelo ícone, abre junto http://127.0.0.1:8830 — radar com relógio, vento no radar,
  clima, remada (selo BOA/MÉDIA/RUIM, limites, gráfico do dia, ondas), RAM/CPU reais, o que ouviu e falou, música e
  e-mails. Sem cockpit: `python3 jarvis.py ouvir --sem-hud`.
- **Terminal de confirmações** (painel TERMINAL do cockpit, à direita, e a janela de terminal da Torre): cada pedido
  vira uma linha — ✔ PRÓXIMA "comando efetuado — seguimos para a próxima (5/50)", ✔ BOA "comando reconhecido —
  adicionamos … à sua playlist pessoal separada", ♪ "tocando agora: …", ✖ quando não deu. A última linha
  (`torre>`) mostra ao vivo o que ela está ouvindo depois do "Torre". "Torre, ajuda" lista os comandos.
- **Resposta rápida:** "próxima", "volta", "pausa", "continua" e "boa" disparam assim que a palavra é reconhecida
  (~0,2 s), sem esperar silêncio. Ao ouvir "Torre", a música abaixa na hora para ela entender o resto. A voz (Piper)
  fica aberta: cada frase sai em ~0,1 s. Clima e remada respondem na hora com o dado do cockpit (renovado a cada 20 min).
  Se não entender, ela pede para repetir e escuta 7 s sem precisar dizer "Torre" de novo.
- **Fone de ouvido (painel FONE do cockpit):** nome do fone Bluetooth, bateria (pilha de 10 gomos: verde, âmbar
  até 40%, vermelha piscando até 15%), volume, codec e luz FONE no topo. "Torre, fone" (ou "bateria") fala a bateria.
  Com 15% e com 5%, ela avisa no terminal e fala no próprio fone. Se o fone desconectar, ela **pausa a música** para
  não sair no alto-falante ("Torre, continua" volta). A Torre ouve pelo microfone do PC, não pelo do fone.
- **HUD do celular:** com a Torre ligada e o celular no mesmo Wi-Fi, abra no celular o endereço que aparece embaixo
  do terminal do cockpit (ex.: `192.168.15.9:8830/celular`) e digite o PIN mostrado ali. Tem estado, o que ela está
  ouvindo, música com botões (volta, pausa, próxima, BOA, volume, modos), o terminal, clima e remada. Os botões não
  fazem a Torre falar: a confirmação aparece no terminal. De fora do PC só abre essa página, e só com o PIN
  (5 erros = 1 min bloqueado). PIN novo: apague `pin_celular` em `.estado.json`. Desligar o acesso pelo Wi-Fi:
  `"celular_no_wifi": false` no config.json. Mostra também a bateria do fone de ouvido. Use `http://` na frente do
  endereço (sem ele alguns navegadores tentam https e não abrem).
- **Buscar música pelo celular:** painel BUSCAR MÚSICA no HUD do celular. Digite artista/música (ou cole um link do
  YouTube: compartilhar → copiar link) e a Torre pesquisa com o yt-dlp (~2-3 s, 8 resultados, nada é baixado). Em cada
  resultado: **▶ AGORA** toca já (depois a lista continua de onde estava); **+ FILA** toca depois desta, e várias
  pedidas tocam na ordem em que você pediu (`loadfile … insert-at` do mpv); **★ BOAS** salva em `musica/boas.json`
  sem precisar tocar. Com o player fechado, ▶/+ abrem o mpv com ela. A fila vale até fechar o player (não é salva).
- **Configurar o fone pelo HUD:** botão **⚙** no painel FONE do cockpit (abre por cima; Esc fecha) ou
  "⚙ CONFIGURAR FONE" no HUD do celular (endereço `/fone`, mesmo PIN). Tem: conectar/desconectar o fone; volume do
  fone e da música; mudo; **SOM** (equalizador da música da Torre: normal, graves+, agudos+, rock, voz/podcast,
  noite sem picos — muda sem parar a faixa); **MODO** (perfil Bluetooth que o fone aceita: música SBC, música SBC-XQ
  com melhor qualidade, ou ligação, que liga o microfone do fone mas piora o som); voz da Torre (volume); quanto a
  música abaixa quando ela fala; pausar ao desconectar; aviso de bateria. Tudo fica salvo em `.estado.json`
  (`fone_prefs`). **ANC:** o Philco PFO09G não deixa o PC controlar cancelamento de ruído (pelo Bluetooth ele só
  oferece áudio, controle de mídia, ligação e uma porta serial do fabricante, sem protocolo aberto); se ele tiver
  ANC, é pelo botão do próprio fone.
- **Som com gráfico e matemática (página do fone, seção SOM):** o gráfico mostra a curva do modo escolhido (quantos
  dB cada frequência ganha ou perde, de 20 Hz a 20 kHz), cada filtro tracejado, o espectro da música tocando agora
  (barras, medido) e como ela soaria sem o modo (calculado). Passe o mouse ou toque para ler os dB numa frequência;
  passe o mouse num modo para ver a curva dele antes de escolher. **Faixas:** arraste as bolinhas (60 Hz a 16 kHz,
  −12 a +12 dB) e vira PERSONALIZADO; muda ao vivo, sem cortar a música. **VER A CONTA** mostra a fórmula de cada
  filtro com os números (coeficientes do biquad, H(z), ganho em dB), as mesmas contas do ffmpeg (`hud/eq.js`),
  conferidas medindo o ffmpeg com tons puros: diferença máxima de 0,06 dB (0,04 dB no compressor do modo noite).
  No modo noite o gráfico vira "entra × sai" (é um compressor, mexe no volume e não nas frequências).
- **Nível em dB (seção NÍVEL):** a Torre escuta o que sai no fone (o monitor da saída de som; nada é gravado, só
  enquanto a página está aberta) e mostra RMS, dB(A) e pico em dBFS, a estimativa em dB SPL no ouvido (referência do
  fone + medido + volume do fone; o volume da música em dB = 60·log₁₀(v), porque o mpv usa curva cúbica), a faixa
  segura (confortável < 70, atenção até 85, perigo acima) e quanto tempo por dia é seguro (NIOSH: 85 dB = 8 h, cada
  +3 dB metade). Sem música tocando, mostra a previsão para música comum. Mostra também quanto daria com música e fone em
  100% (conferido: previu 78,6 dB e mediu 78,2 dB no mesmo trecho). A referência (100 dB, limite europeu
  EN 50332) é ajustável. Avisa "DISTORCENDO" só quando o reforço do modo passa do máximo; pico em 0 dBFS sem
  reforço é a própria gravação (normal).
- **Curva de volume do fone (`fone-curvas.json`):** o volume do fone quem aplica é o próprio fone, com a curva dele; o
  PC só manda um degrau de 0 a 127 (AVRCP, lido do BlueZ). Medida do Philco em 15/12 com o microfone do notebook (fone
  pendurado na tela, tom de 1 kHz, só o bin de 1 kHz numa DFT de 2 s): tem **17 níveis**, nível = (degrau + 1) // 8,
  cerca de **3 dB cada** (nível 16 = 0 dB, nível 1 = −45 dB). O **nível 0** (fone abaixo de ~5%) ficou abaixo do que o
  microfone mede: no máximo −65 dB, então ali o NÍVEL mostra "≤". Fone sem curva medida usa a cúbica do PipeWire
  como palpite (que errava: dizia −18 dB em 50%; o Philco dá −24). Roteiro da medição: pedir ao Claude.
- **Modo conversa (bate-papo livre com pesquisa):** "Torre, modo conversa" (ou "conversa", "pergunta", "pesquisa",
  "bate-papo"). Ela diz "Pode perguntar" e grava o que você falar, até você ficar 1,3 s em silêncio. O áudio vai para o
  **Gemini** (Google), que entende a fala e, quando precisa, pede uma pesquisa: a própria Torre pesquisa na
  Wikipédia e no Google Notícias, de graça e sem cadastro, e devolve os resultados para ele. A resposta é falada e
  aparece no terminal e no bate-papo (`/papo`) com as fontes. Ele lembra do assunto, então dá para emendar perguntas. Para sair: "chega", ou
  fique 8 s calado. A música fica baixinha durante a conversa.
  **Ligar:** crie uma chave grátis em https://aistudio.google.com/apikey (conta Google → "Create API key") e cole
  em `config.json` → `conversa` → `chave_gemini`. Desligar o modo: `"ligado": false`. **Privacidade:** no plano
  grátis o Google pode usar o que você manda (o áudio das perguntas) para melhorar os produtos dele. Fora do modo
  conversa, nada da sua voz sai do PC. A pesquisa do próprio Google dentro do Gemini é paga, por isso a Torre faz a
  pesquisa sozinha. Modelo: `gemini-flash-lite-latest` (responde em ~1-3 s; uma pergunta com pesquisa leva ~6-8 s).
  Os flash "grandes" pensam 17-28 s antes de responder e vivem lotados no plano grátis, por isso não servem para voz.
  Se o modelo der erro, estiver lotado ou demorar mais de 20 s, a Torre tenta sozinha as reservas
  (`gemini-3.5-flash-lite`, depois `gemini-flash-latest`). Se o Google trocar os nomes, mude `modelo` no config.json.
- **Bate-papo escrito (`/papo`):** botão **💬 BATE-PAPO** no painel COMMS do cockpit, ou o link "BATE-PAPO COM A
  TORRE" no HUD do celular (mesmo PIN). Escreva e a Torre responde ali mesmo, por escrito (mesmo Gemini grátis, com
  pesquisa). Escrever e falar são **uma conversa só**: dá para começar escrevendo e continuar pelo modo conversa, e
  ela segue o assunto. Cada resposta tem **🔊 LER EM VOZ ALTA**; o botão **🎙 FALAR COM A TORRE** começa o modo
  conversa por voz sem precisar dizer "Torre". A conversa fica guardada em `.papo.json` (só neste PC); **LIMPAR** apaga.
- **Mandar por e-mail:** cada resposta do bate-papo tem **✉ MANDAR POR E-MAIL**, e por voz **"Torre, manda por
  e-mail"** (ou "envia… correio") manda a última resposta. Sai da conta da própria Torre (config.json → `envio`) para
  o seu e-mail, com cara profissional: "Olá, Eduardo," + sua pergunta + a resposta + fontes + assinatura, em HTML e
  em texto puro. Depois de enviado, o botão vira **ENVIADO ÀS hh:mm**; se der erro, o motivo aparece na faixa âmbar
  da página e no terminal (linha E-MAIL). A caixa da Torre não é lida: responder ao e-mail não chega nela.
- **Diário por e-mail (`diario.py`):** toda **meia-noite** a Torre manda o resumo do dia que acabou: quantos pedidos
  você fez ao Claude, em que conversas (título, horário e os pedidos principais), os projetos mexidos (+/− linhas) e
  até 6 **prints do código** que mudou (imagens de editor: verde = linha nova, vermelho = apagada). Na virada de
  domingo para segunda vai também o **balanço da semana**, com gráficos (pedidos por dia e linhas por projeto), o dia
  a dia, as conversas da semana e os destaques do código. Dia sem nada não manda e-mail.
  De onde vem: o histórico do Claude Code (`~/.claude/projects`, só o que você escreveu) e uma "foto" dos arquivos
  de código da pasta Mello que a Torre tira toda meia-noite em `.diario/foto` e compara com a da véspera (pega
  também o que você mudar à mão). Ficam fora: `config.json`, `.json` em geral, arquivos com "senha/token/secret" no
  nome, `node_modules` e afins; chaves e senhas dentro do código aparecem como •••.
  Agendado pelo timer `torre-diario` (systemd do usuário; se o PC estiver dormindo à meia-noite, roda ao acordar; se
  o envio falhar, tenta de novo a cada 10 min). Registro em `.diario/diario.log`.
  Ver antes: `python3 diario.py --previa` (dia de hoje) ou `--previa-semana`, que salvam o HTML em `.diario/`;
  com `--enviar` manda a prévia de verdade. Desligar: `systemctl --user disable --now torre-diario.timer`.
- **VS Code:** **"Torre, código"** (ou "editor", "visual estúdio", "programar") ou o botão **⌨ VS CODE** do COMMS
  abre o VS Code na pasta Mello. Desde 18/12 o VS Code está em `~/tools/vscode` (pacote oficial, sem Flatpak, para
  o terminal dele enxergar o Java, o Maven e o Node do PC), com o comando `code` em `~/.local/bin`. Atualizar: o
  próprio VS Code avisa; se não conseguir sozinho, baixe o `.tar.gz` em code.visualstudio.com e troque a pasta.
- **Treino (IA × IA):** `python3 jarvis.py treino` (ou `treino 8` para 8 falas; `--texto` sem voz). Duas personas
  do Gemini conversam em voz alta: a **Torre** faz um tour curto por ela mesma e o **Inspetor** (mesma voz, mais
  grave) sugere melhorias. No fim, um revisor descarta o que ela já tem e o que estiver errado, e as até 3 melhores
  ideias ficam em `treino/AAAA-MM-DD-HHMM.md`. Elas recebem só este LEIA-ME e a lista de funções (nada do
  config.json; IPs e e-mails saem). Modelo: `gemini-3.5-flash` (mude em `conversa` → `modelo_treino`); a próxima
  fala é pensada enquanto a anterior toca. São ideias de IA: confira antes de fazer.
- **Bom dia automático:** todo dia às 8h30 (timer do systemd: `systemctl --user list-timers`) ele fala data, clima,
  remada e e-mails; desligar com `"bom_dia_automatico": false` no config.json.
- **Terminal:** `python3 jarvis.py bom-dia | clima | remada | emails | hora | falar "texto"` (`--texto` = sem voz).
- **Registro (`torre.log`):** a janela da Torre some junto com ela, então o motivo de cada fechamento fica anotado
  aqui: quando ligou, cada saída com o porquê (“fechar”, janela fechada, Ctrl+C, erro com o rastro do Python), erros
  em tarefas de fundo, quedas do microfone, quando o PC dormiu e um sinal de vida a cada 5 min (com a RAM livre). Se
  ela for morta sem poder avisar, a próxima partida anota que a anterior sumiu e a hora do último sinal de vida.
  Para ver o fim: `tail -30 ~/Documentos/Mello/jarvis/torre.log`. Passando de 512 KB, o antigo vira `torre.log.1`.
  Se o microfone (`arecord`) parar sozinho, como pode acontecer quando o PC dorme e acorda, ela reabre em vez de
  fechar; desiste só depois de 5 quedas seguidas. Antes de 18/12, ela fechava calada nesse caso.

## Configurar (config.json)
Para começar, copie `config.exemplo.json` para `config.json` e preencha (o `config.json` fica fora do Git: tem senhas).
- `remada`: ponto do mar, janela de horas e limites de vento/rajada (nós) e onda (m) para "boa" e "mais ou menos".
- `email`: para o Gmail, crie uma **senha de app** (Conta Google → Segurança → Senhas de app; precisa da
  verificação em duas etapas) e cole em `senha_de_app`, com seu e-mail em `usuario`. Ele só lê remetente e
  assunto dos não lidos e não marca nada como lido.
- `envio`: a conta **da Torre** que manda os e-mails (um Gmail próprio dela).
  `chamar_de` = como ela chama você ("Olá, Eduardo,"); `usuario` = a conta dela; `senha_de_app` = a senha de app
  **dessa** conta (os espaços podem ficar); `para` = o seu e-mail. Envia por `smtp.gmail.com`, porta 587.
  Erro "535 Username and Password not accepted" = endereço ou senha errados.
  Cuidado ao colar: o texto tem que ficar **dentro das aspas**, numa linha só, senão a Torre nem abre.
