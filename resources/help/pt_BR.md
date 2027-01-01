# Ajuda do DiskManager

## Início rápido

- O DiskManager inicia com o sistema e fica na bandeja do sistema (ao lado do relógio).
- Ele vigia os discos sozinho: consulta-os a cada 5 minutos e avisa se algo estiver errado.
- Clique no ícone da bandeja para ver o estado ou abrir a janela do programa.
- Para verificar um disco agora mesmo, clique em **Verificação completa** no cartão dele.

## O que as cores significam

O ícone da bandeja mostra o pior estado entre todos os discos:

- **Verde** — todos os discos estão bem. No cartão: **Tudo bem**.
- **Amarelo** — há um aviso: abra o programa e leia o motivo. No cartão: **Requer atenção**.
- **Vermelho** — um problema sério: copie os arquivos importantes o quanto antes. No cartão: **O disco pode falhar**.
- **Preto** — o disco não responde ou a conexão cai: verifique primeiro o cabo e a alimentação. No cartão: **Problema do controlador ou do cabo**.
- **Cinza** — ainda não há dados: o disco acabou de ser conectado ou não informa seu estado (por exemplo, com alguns adaptadores USB). No cartão: **Sem dados**.

## Menu do ícone da bandeja

Clique com o botão direito no ícone da bandeja para abrir o menu:

![Menu do ícone da bandeja](images/pt_BR/tray_menu.png)

- **Estado** — todos os discos com pontos coloridos (as cores estão descritas acima), modelo e número de série. Cada disco tem seu próprio submenu: verificação de montagem, diagnóstico e cópia dos dados desse disco.
- **Modo: Auto** — mostra o modo de operação atual; um clique alterna entre automático e manual.
- **Revogar todas as permissões da IA** — cancela imediatamente tudo o que você permitiu à IA. O item mostra o número de permissões ativas; se não houver nenhuma, fica inativo.
- **Abrir o aplicativo** — abre a janela do programa.
- **Sair** — fecha o programa por completo; o monitoramento dos discos é interrompido.

Os demais itens abrem as seções do programa com o mesmo nome.

Assim aparece a lista de discos em **Estado**:

![Menu do ícone da bandeja](images/pt_BR/tray_status.png)

## Seções do programa

- **Visão geral** — um cartão por disco: o veredito em palavras simples, o motivo e um botão com a ação certa. **Detalhes** abre os valores SMART, os gráficos e a previsão. Também mostra as partições montadas: nome, sistema de arquivos, espaço usado e livre.
- **Histórico de verificações** — todas as verificações e ações de todos os discos, com filtros. O relatório de qualquer verificação pode ser aberto, copiado ou salvo.
- **Diagnóstico** — verificações separadas: autoteste, superfície, registro de erros, cabo e porta, detecção de pendrive falso.
- **Manutenção** — liberação do espaço não usado do SSD (TRIM), economia de energia e ruído, reparo de setores, firmware, reinício de um disco travado. O botão **Apagar disco…** preenche o disco com zeros antes da venda: não será possível recuperar os dados.
- **Recuperação de dados** — cópia de um disco que está falhando, busca de arquivos apagados, recuperação de partições, verificação do sistema de arquivos.
- **Teste de velocidade** — velocidade de leitura e gravação comparada com o normal para esse tipo de disco. **Gráfico rápido de velocidade…** mostra em cerca de um minuto a velocidade em todo o disco e não grava nada.
- **Configurações** — idioma, aparência, tamanho da fonte, inicialização, frequência das verificações, acesso da IA, componentes.

## Verificação completa

O botão **Verificação completa** no cartão abre a verificação completa. Ela segue por etapas: estado SMART, registro de erros do disco, registro do sistema, tempo de resposta, autoteste curto e previsão. As etapas longas são escolhidas à parte: leitura de toda a superfície, autoteste longo, teste de velocidade, verificação do pendrive.

- A verificação pode ser pausada, parada e continuada depois, mesmo após reiniciar o programa.
- Uma única etapa pode ser executada à parte com o botão **Só esta**.
- Durante a verificação o computador não entra em suspensão sozinho.
- No fim você vê o resultado: **Disco em bom estado**, **Há observações**, **Copie os dados importantes** ou **Verificação não concluída**.
- **Salvar relatório** salva o resultado em um arquivo, e o registro fica em **Histórico de verificações**.
- Velocidade, latência e IOPS no relatório vêm de um único teste, cujo nome aparece ao lado. **SEQ1M** são blocos grandes em sequência; **RND4K**, blocos pequenos aleatórios, sempre muito mais lentos.

## Quando o programa avisa

A notificação chega nestes casos:

- **O estado geral ficou amarelo ou vermelho.** A notificação chega no momento da mudança. Enquanto a cor não muda, ela não se repete, mesmo que outro disco também tenha observações. O quadro completo está sempre em **Visão geral**.
- **Um disco parou de responder.** O programa encontrou erros de conexão no registro do sistema ou não recebeu resposta. O ícone fica preto e a janela do programa se abre.
- **O desgaste mecânico cresce rápido.** Um disco rígido estacionou as cabeças ou parou mais de 15 vezes em 24 horas. Repete-se no máximo a cada 6 horas. Um modo mais suave em **Economia de energia e ruído** costuma ajudar.
- **Uma IA pede permissão** para um teste ou reparo (veja a seção sobre assistentes de IA).

Para não incomodar, o mesmo aviso sobre um disco chega no máximo uma vez a cada 5 minutos, e um aviso crítico no máximo uma vez por minuto.

**Como configurar.** Os avisos sobre o estado dos discos são ligados em **Avisar se um disco tiver problema**, na seção **Configurações**. Os avisos de erros do controlador e a forma de entrega ficam no mesmo lugar, atrás do botão **Para especialistas…**.

## Como os erros são contados

O próprio disco mantém contadores de erros. A maioria se acumula durante toda a vida do disco e nunca é zerada, por isso erros antigos, sozinhos, não são motivo de alarme.

**A regra principal: o que alarma é o crescimento, não o número.** O programa guarda o valor do contador pelo número de série do disco. Se ele cresceu, o aviso permanece por 7 dias após o último aumento. Se o contador fica parado por 7 dias (por exemplo, você trocou o cabo), o aviso some sozinho.

- Na primeira vez que o programa vê um disco, o número atual vale como ponto de partida.
- Se o número de série é desconhecido, não dá para verificar o crescimento, e qualquer número acima de zero é tratado como problema.
- Setores instáveis são exceção: não são histórico acumulado, e sim um problema de agora, por isso sempre geram alarme.
- Danos no próprio disco (setores substituídos e incorrigíveis, erros de mídia) também são exceção: enquanto o programa não confirmar que o número não cresce, o status fica amarelo. Se não cresce, o status fica verde e, com 50 ou mais, aparece uma observação sobre danos antigos. Erros de mídia NVMe deixam o status amarelo com qualquer número.

| Valor | Amarelo | Vermelho |
|---|---|---|
| Temperatura de disco SATA | a partir de 45 °C | a partir de 65 °C |
| Temperatura de NVMe | a partir de 70 °C | a partir de 80 °C |
| Setores substituídos, SATA (crescendo) | a partir de 1 | a partir de 50 |
| Setores instáveis | — | a partir de 1 |
| Erros de leitura incorrigíveis (crescendo) | — | a partir de 1 |
| Erros de transferência dentro do disco, End-to-End (crescendo) | — | a partir de 1 |
| O disco não respondeu a tempo (crescendo) | a partir de 1 | a partir de 10 |
| Erros de cabo, CRC (crescendo) | a partir de 1 | nunca |
| Desgaste de NVMe | a partir de 85% | a partir de 98% |
| Desgaste de outros SSDs | a partir de 80% | a partir de 95% |
| Memória reserva de NVMe | perto do limite | no limite ou abaixo |
| Erros de integridade de NVMe (crescendo) | a partir de 1 | — |
| Entrada no registro de erros do disco | nas últimas 24 horas de uso | — |
| Autoteste ou avaliação geral SMART | — | reprovado |

Erros de cabo nunca deixam um disco vermelho: quase sempre a culpa é do cabo ou do conector, não do disco.

## Como a previsão é feita

A previsão mostra o risco de falha, o tempo esperado e a confiança da estimativa. Ela é calculada pelas regras do programa, não por uma IA.

- Cada problema soma pontos: um valor abaixo do limite do fabricante, 20; um contador crítico que cresce, 15; um menos importante, 5. Temperatura, desgaste e horas de uso também contam.
- A soma define o nível: **Baixo** — menos de 15, **Médio** — a partir de 15, **Alto** — a partir de 40, **Crítico** — a partir de 70.
- A lista **Sensibilidade**, atrás do botão **Para especialistas…**, muda o rigor: em alta os limites caem 10 pontos, em baixa sobem 10.
- É uma probabilidade, não uma garantia. Um disco pode falhar sem aviso, por isso você sempre precisa de um backup.

## O que fazer se um disco pode falhar

1. **Copie os arquivos importantes** para outro disco ou para a nuvem. Isso é o principal.
2. Se o disco trava, faz cliques ou some, abra **Recuperação de dados** → **Copiar o disco inteiro**: a cópia começa pelas áreas saudáveis.
3. **Não formate nem repare o disco** antes de copiar os dados: isso acelera a falha.
4. Não reinicie o computador sem necessidade: o disco pode não ligar de novo.
5. Se tiver dúvidas, clique em **Relatar um problema** nesta seção e envie o arquivo a um especialista.

## Diferença entre HDD e SSD

- **HDD** — disco rígido com pratos giratórios. Mais lento, faz ruído, teme impactos, tem desgaste mecânico. Mais barato para a mesma capacidade.
- **SSD** — memória sem partes móveis. Mais rápido, silencioso, não teme trepidação, mas aceita um número limitado de gravações.
- **NVMe** — o tipo mais rápido de SSD, ligado diretamente à placa-mãe.

O programa escolhe as verificações pelo tipo de disco: no HDD importa mais a superfície, no SSD, a vida útil restante.

## Por que faltam informações via USB

Muitos adaptadores USB **não repassam** os dados de autodiagnóstico do disco, e o programa não consegue obtê-los.

- Não é defeito: o disco pode estar totalmente saudável.
- Na lista, esse disco costuma aparecer em cinza.
- Tente outro adaptador ou porta e, para uma verificação precisa, conecte o disco dentro do computador.
- A cópia de arquivos e a verificação da superfície costumam funcionar via USB.

## Pen drives e cartões de memória

Pen drives não informam o próprio estado de saúde. Isso não é defeito.

- Em vez de um veredito, o cartão mostra **Sem autodiagnóstico**; mostra também nome, rótulo, sistema de arquivos e espaço.
- Em **Detalhes** não há temperatura, horas de uso, previsão nem valores SMART: um pen drive não os tem.
- **Verificação completa** abre a verificação. A **Verificação do pen drive** mostra se a capacidade real corresponde à anunciada.
- O sistema pode avisar que o pen drive está ficando sem espaço. Isso é normal: os arquivos de teste são apagados após a verificação.
- O teste de velocidade funciona em pen drives.
- Na **Verificação completa**, o teste de velocidade de um pen drive ou cartão apenas o lê: nada é gravado, e funciona mesmo que o cartão não esteja aberto no gerenciador de arquivos. A velocidade de gravação é medida na seção **Teste de velocidade**.
- Um cartão **Sem dados** significa que o disco está conectado, mas não pôde ser lido: aparecem o modelo e o tamanho.
- **Apagar disco…** em Manutenção preenche um pen drive ou cartão com zeros. O cartão não tem número de série — em vez disso, o assistente pede para digitar o nome do disco (por exemplo, sdg) da lista à esquerda.
- Se você removeu ou trocou o cartão, reabra o assistente: antes de escrever, o programa confere se a mesma mídia ainda está no lugar e recusa se ela mudou.
- O botão **Verificar leitor e cartão** em «Detalhes» descobre o que está errado: o leitor, o contato ou a própria mídia. A verificação apenas lê os dados e pede a senha.
- Respostas da verificação: «o leitor não responde» — verifique o leitor, o cabo e a porta; «sem cartão ou sem contato» — insira o cartão até o fim; «não inicializa» — reinsira o cartão ou use outro leitor; «não reconhecido» — o cartão não informa sua capacidade; «a mídia não pode ser lida» — não a formate, recupere os dados; “áreas verificadas são lidas” — a verificação rápida passou, mas só “Verificação completa” examina o cartão inteiro. O andamento e o resultado de cada etapa aparecem nos detalhes.
- Se a culpa for do próprio leitor, a verificação diz isso e mostra as respostas dele. «Responde com o número errado» é um defeito do leitor, não do cartão: o botão **Contornar o erro do leitor** ativa a leitura apesar dele. O leitor se desconecta por alguns segundos e volta; até reiniciar, os cartões nele ficam somente para leitura. «Silencia durante a leitura» — troque a porta ou o leitor. «Lido de formas diferentes» — copie com **Resgatar arquivos**.
- O programa reconhece um cartão pela marca do seu sistema de arquivos. Se erros já foram encontrados nele, uma notificação e uma linha no cartão aparecem ao conectar; uma nova verificação sem erros remove o aviso, mas o registro do erro permanece no histórico. Formatar muda a marca — o cartão pode não ser reconhecido; uma cópia clonada por imagem mantém a mesma marca.
- O cartão também mostra «Este cartão ainda não foi verificado» para um cartão novo e avisa «O cartão ou o leitor está falhando» em caso de erros de leitura ou resets frequentes da porta USB no registro do sistema.
- Nos **Detalhes** do cartão, o bloco **Leitor de cartões** mostra o modelo do leitor e seus slots — qual tem cartão e qual está vazio.
- O botão **Resgatar arquivos** no cartão e em **Detalhes** copia arquivos de um cartão defeituoso: ele é montado somente leitura, cada arquivo é lido duas vezes e comparado. Se o leitor travar — pausa, desconecte e reconecte; continuar em outro cartão é recusado. «Danificado» significa que o arquivo foi lido, mas as leituras divergiram; o ilegível não volta — uma imagem é criada para isso.
- O botão **Criar imagem** salva todo o cartão de memória em um único arquivo em outro disco: escolha o disco na lista, nada nele é apagado. Use **Arquivo de imagem…** para escolher outra pasta. Se o cartão estiver aberto no sistema, o programa oferece desmontá-lo. Os leitores conectados, mesmo vazios, aparecem no fim do resumo.
- Se nem tudo foi resgatado, clique em **Repetir no modo suave** no relatório. Há três opções: blocos pequenos (o leitor trava), mais releituras (as leituras divergiram) e manter a parte legível (o arquivo não é lido). Só os arquivos danificados e não resgatados são repetidos.
- O botão **Extrair arquivos da imagem** no relatório de resgate extrai os arquivos de uma imagem já criada: primeiro pelos registros do sistema de arquivos — assim voltam nomes e pastas, uma caixa inclui também os apagados — e o que o sistema de arquivos esqueceu o PhotoRec encontra por conteúdo. O método «por conteúdo» não conhece nem nomes nem pastas: esses arquivos chegam como f0001.jpg. Até resgatar os dados, não use o cartão nem o formate — novas fotos sobrescrevem as apagadas. «Danificado» — o arquivo não foi lido por completo ou o decodificador achou corrupção; esses arquivos não são apagados.


## Backup agendado

O DiskManager **não faz** backups agendados. Para isso existem programas testados:

- **[Déjà Dup](https://wiki.gnome.org/Apps/DejaDup)** — cópia automática e simples dos seus arquivos.
- **[Timeshift](https://github.com/teejee2008/timeshift)** — instantâneos do sistema para voltar atrás após uma atualização ruim.

A seção **Recuperação de dados** serve para outro caso: ela salva dados de um disco que já está falhando. Confira com atenção qual disco foi escolhido como destino: tudo nele será apagado.

## Relatar um problema

1. Clique em **Relatar um problema** nesta seção e escolha onde salvar o arquivo ZIP.
2. Anexe o arquivo a um relato de problema no [GitHub](https://github.com/solvikit/diskmanager/issues).
3. Ele contém apenas informações técnicas: estado do disco, histórico, previsão e dados do sistema. **Não há arquivos pessoais**, e o número de série fica oculto, mas o modelo do disco aparece.

Se houver vários discos, o arquivo trata do disco selecionado ou, se nenhum estiver selecionado, do primeiro da lista.

## Modos simples e especialista

- **Simples** — recomendado para todos: textos claros e só ações seguras.
- **Especialista** — detalhes técnicos e operações perigosas.

**Como ligar:** **Configurações** → **Para especialistas…** → **Avançado** → **Modo especialista** → **Ativar**. Será preciso digitar a frase `I KNOW WHAT I AM DOING`. O mesmo botão desliga, sem confirmação.

**O que aparece:** as abas **Dependências e base de conhecimento** e **Servidor MCP**, o reparo do sistema de arquivos, a reinicialização do disco por hardware e as descrições técnicas.

O seletor de modo de operações no menu do ícone funciona à parte: no modo **Auto** o programa só observa, e as ações perigosas só ficam disponíveis no modo **Manual**.

## Configurações e componentes

- **Idioma e tamanho da fonte.** O novo idioma vale depois de reiniciar o programa.
- **Frequência das verificações.** De uma vez por minuto a uma vez por hora; normalmente 5 minutos bastam.
- **Avisos por e-mail…** O programa envia um e-mail quando um disco começa a falhar. Os e-mails só são enviados enquanto ele está em execução.
- **Componentes.** No fim da seção aparece quais programas faltam e para que servem. Instale-os com o botão **Instalar**.
- As configurações ficam em `~/.config/diskmanager/config.ini` e o histórico em `~/.local/share/diskmanager/`.

## Assistentes de IA: conexão por MCP

Você pode conectar o programa a um assistente de IA que aceite o protocolo MCP (por exemplo, Claude, Cursor ou Windsurf). Ele poderá ler os dados dos discos, explicá-los em palavras simples e, com a sua permissão, iniciar verificações. O acesso vem desligado por padrão.

**Como conectar:**

1. No programa, abra **Configurações** → **Acesso da IA** e ligue **Permitir que assistentes de IA usem o programa**.
2. Adicione o servidor às configurações MCP do seu assistente de IA:

```
{
  "mcpServers": {
    "diskmanager": {
      "command": "/opt/diskmanager/bin/diskmanager-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

3. Para o Claude Code basta um comando: `claude mcp add diskmanager -- /opt/diskmanager/bin/diskmanager-mcp`
4. Reinicie o assistente de IA e pergunte: “Quais discos estão conectados?”

**O que a IA pode ler:** a lista de discos, os valores SMART, a previsão, o histórico de verificações, o registro de erros do disco e a evolução de qualquer valor.

**Importante sobre privacidade.** O programa em si não envia dados dos discos para a internet. Mas o assistente de IA recebe os modelos, números de série e valores dos discos e, se ele funciona na nuvem, esses dados chegam ao dono dele. Se isso não servir para você, use uma IA local (seção sobre o Ollama).

## Análise e previsão com IA

Com o assistente conectado, pergunte com palavras comuns. Exemplos:

- “Verifique o estado de todos os discos e diga qual devo trocar primeiro.”
- “Mostre como mudaram os setores substituídos em /dev/sda e explique se o crescimento está acelerando.”
- “Compare a última verificação da superfície com a anterior.”
- “Leia o registro de erros: o problema está no disco ou no cabo?”
- “Faça uma previsão para seis meses com base no desgaste do SSD e na temperatura.”
- “Faça um plano: o que verificar hoje e o que verificar daqui a um mês.”

**Como obter uma resposta útil:**

- Deixe o programa funcionar pelo menos alguns dias: as tendências vêm do histórico acumulado.
- Peça que a IA cite os valores e as datas em que se baseia e compare com o programa.
- A previsão da IA é uma opinião. Ela não muda a avaliação do programa, e a decisão de trocar o disco é sua.

**Testes e reparos a pedido da IA.** Três itens em **Acesso da IA** permitem que a IA peça ações. Todos vêm desligados por padrão:

- **Testes sem gravação: autoteste, verificação da superfície** — os dados não mudam.
- **Reparo do sistema de arquivos e teste badblocks** — grava no disco, então faça uma cópia antes.
- **Ações perigosas: regravação de setores e reinicialização do disco** — parte dos dados pode ser perdida.

**Como funciona:**

1. A IA pede e aparece uma janela: qual disco, o que ela quer fazer, por quanto tempo e por quê.
2. **Permitir…** pede a senha, **Mudar o alcance** permite retirar o que sobra. Fechar a janela significa recusar.
3. Ações perigosas exigem uma marcação à parte e a resposta se existe cópia dos dados.
4. Quando o prazo acaba, a IA não pode começar nada novo, mas o que já começou será concluído. **Revogar todas as permissões da IA** interrompe isso também.

No disco do sistema a IA só pode fazer o autoteste. Formatar, apagar e copiar discos nunca fica disponível para a IA.

## IA local (Ollama)

Recurso experimental: um modelo no seu computador explica a previsão em palavras simples. Os dados não vão para a rede. **O risco é sempre avaliado pelas regras do programa**, o texto da IA não influencia.

1. Instale o Ollama: `curl -fsSL https://ollama.com/install.sh | sh`
2. Baixe um modelo, por exemplo: `ollama pull qwen2.5:3b`
3. Abra **Configurações** → **Para especialistas…** e ligue **Ativar a camada LLM (explicações e recomendações)**.
4. Clique em **Verificar a conexão** e, se quiser, escolha um modelo.

- **Modos:** **Só explicações** ou **Explicações + recomendações** (os conselhos são marcados à parte).
- **Onde aparece:** no bloco **Explicação da IA (experimental)** da previsão e em uma linha do relatório da verificação completa.
- O modelo recebe apenas fatos técnicos: tipo de disco, temperatura, problemas encontrados. Número de série e caminhos de arquivos não são passados.
- Se o Ollama estiver desligado ou demorar, o bloco simplesmente não aparece.
- Modelos pequenos podem errar e dominar pior alguns idiomas.

## Atalhos de teclado

- **F5** — atualizar o estado dos discos.
- **F1** — abrir a ajuda.
- **Ctrl + ,** — abrir as configurações.

## Perguntas frequentes

**O programa não vê um disco.** Reconecte-o. Se ele também não aparece em outros programas, o problema está no cabo, na porta ou no próprio disco.

**A senha de administrador é pedida.** Algumas verificações exigem direitos do sistema. Se você cancelar, a verificação simplesmente não começa.

**Há muitos erros, mas o disco está verde.** É o esperado se os erros são antigos e não crescem mais. Veja a seção sobre os contadores.

**Como fechar o programa por completo.** Clique com o botão direito no ícone da bandeja → **Sair**. Se você só fechar a janela, o monitoramento continua.

**Dá para trabalhar pelo terminal?** Sim, para ler dados: `/opt/diskmanager/bin/diskmanager-cli status`. Todos os comandos aparecem com `--help`.

## Para experientes: técnicas no nível do Victoria

- **Verificação da superfície** — leitura de todo o disco com um mapa de atrasos. Áreas acima de 150 ms ainda são lidas, mas com dificuldade. Os dados não mudam. O programa lembra os pontos lentos e ilegíveis, e o relatório da próxima verificação mostra quais continuam, sumiram ou apareceram.
- **Renovar blocos lentos** — um bloco lento é lido e regravado com os mesmos dados, e o próprio disco decide se troca o setor. Só para HDD sem adaptador USB. O programa desmonta as partições e depois as monta de novo. Após a gravação, ele relê os blocos e o mapa mostra o novo tempo de resposta. Faça uma cópia antes: uma queda de energia durante a gravação destrói o bloco.
- **Teste de posicionamento** — leituras com saltos das cabeças. De 5 a 15 ms constantes é normal em um HDD; uma grande variação indica desgaste mecânico. Os dados não mudam.
- **AAM** — um ajuste antigo de “mais silencioso ou mais rápido”. Discos posteriores a 2010 costumam ignorá-lo.
- **HPA e DCO** — área oculta e ajuste de capacidade de fábrica. Somente leitura: removê-los pode danificar as partições.
- **Senha do disco (ATA Security)** — só o estado é mostrado: uma senha esquecida bloqueia o disco para sempre.

**O que o programa não faz de propósito:** não acessa diretamente as portas do controlador, não altera as tabelas de serviço do firmware e não desliga cabeças. Para isso são necessários equipamentos de laboratório como o PC-3000.
