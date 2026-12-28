<p align="center">
  <img src="../resources/diskmanager.svg" width="96" alt="">
</p>

<h1 align="center">DiskManager</h1>

<p align="center"><a href="../README.md">English</a> · <a href="../README.ru.md">Русский</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.es.md">Español</a> · <b>Português</b> · <a href="README.de.md">Deutsch</a> · <a href="README.fr.md">Français</a></p>

<p align="center">
  <a href="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml"><img src="https://github.com/solvikit/diskmanager/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/solvikit/diskmanager/releases/latest"><img src="https://img.shields.io/github/v/release/solvikit/diskmanager" alt="Release"></a>
  <a href="../LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License: GPL-3.0-only"></a>
</p>

> **Importante:** o DiskManager monitora a saúde dos discos. Sempre faça backup antes de usar qualquer função de recuperação. Veja os [avisos de risco](RISK_WARNINGS.md) (em inglês).

Um aplicativo de desktop para Linux que acompanha a saúde dos seus discos e avisa antes que você perca dados. Ele fica na bandeja do sistema, lê o SMART com ferramentas consagradas e explica os resultados em linguagem simples: o que está acontecendo, onde é seguro clicar e onde não é.

![Visão geral](screenshots/pt_BR/summary.png)

## Recursos

- **Monitoramento na bandeja** — um ícone resume o estado de todos os discos, e cada disco tem seu menu
- **Verificação completa** — um botão executa todas as etapas e traz uma conclusão clara e um relatório detalhado
- **Diagnóstico** — autotestes SMART, registro de erros, cabo e porta, desgaste do SSD, temperatura
- **Verificação da superfície** — um mapa das áreas lentas e ilegíveis; o próximo relatório mostra o que mudou
- **Manutenção** — TRIM, verificação de sistemas de arquivos, renovação de blocos lentos, apagamento do disco antes da venda
- **Recuperação de dados** — cópia guiada de discos com defeito com ddrescue e OpenSuperClone, detecção de pendrives falsificados (F3)
- **Teste de velocidade** — medições com fio e um gráfico rápido de leitura do disco inteiro
- **Alertas por e-mail** — uma mensagem quando um disco começa a falhar (enquanto o aplicativo está aberto)
- **Acesso para IA (MCP)** — somente com a sua permissão e por tempo limitado. A IA nunca pode formatar, apagar ou clonar discos. Veja [SECURITY.md](../SECURITY.md) (em inglês)
- **15 idiomas** — na interface e na ajuda integrada

| Diagnóstico | Manutenção | Recuperação de dados |
|---|---|---|
| ![Diagnóstico](screenshots/pt_BR/diagnostics.png) | ![Manutenção](screenshots/pt_BR/maintenance.png) | ![Recuperação de dados](screenshots/pt_BR/recovery.png) |
| **Histórico de verificações** | **Teste de velocidade** | **Configurações** |
| ![Histórico de verificações](screenshots/pt_BR/history.png) | ![Teste de velocidade](screenshots/pt_BR/speedtest.png) | ![Configurações](screenshots/pt_BR/settings.png) |

## Instalação

Requer Debian 12, Ubuntu 24.04 ou mais recente (ou uma distribuição baseada neles).

1. Baixe `diskmanager_<version>_all.deb` da [versão mais recente](https://github.com/solvikit/diskmanager/releases/latest).
2. Clique duas vezes no arquivo: a instalação será aberta no gerenciador de pacotes.
3. Confirme. O aplicativo aparecerá no menu e iniciará junto com o sistema.

Ou no terminal, a partir da pasta de downloads:

```bash
sha256sum -c diskmanager_*_all.deb.sha256   # opcional: requer o arquivo .sha256 da mesma versão
sudo apt install ./diskmanager_*_all.deb
```

As atualizações são instaladas da mesma forma, por cima da versão anterior. Para remover: `sudo apt remove diskmanager`.

**Outras distribuições:** no Arch, Fedora ou NixOS, execute a partir do código-fonte (abaixo). Contribuições de `PKGBUILD` ou `.spec` são bem-vindas.

## Executar a partir do código-fonte

Instale primeiro os [pré-requisitos do sistema](../CONTRIBUTING.md#running-from-source) (em inglês). A CI verifica Ubuntu 24.04 com Python 3.12; é necessário Python 3.11 ou mais recente.

```bash
git clone https://github.com/solvikit/diskmanager.git
cd diskmanager
python3 -m venv venv && venv/bin/pip install -r requirements.txt   # uma única vez
venv/bin/python3 main.py
```

Ao executar a partir do código-fonte, instale uma vez o programa auxiliar que lê o SMART: `scripts/setup_pkexec_helper_policy.sh`. O pacote `.deb` faz isso automaticamente.

## Segurança

- **Não execute o aplicativo como root.** Ele pedirá a senha de administrador quando for necessário.
- **Faça backup** antes de qualquer operação de recuperação.
- **O modo automático apenas lê**: nada é gravado nos discos.
- **Operações perigosas pedem várias confirmações.**

## Ajuda e contato

- [Guia do usuário](../resources/help/pt_BR.md) (em português)
- Encontrou um erro ou tem uma ideia? [Abra uma issue](https://github.com/solvikit/diskmanager/issues/new/choose), em inglês ou russo.
- Encontrou uma vulnerabilidade? [Avise em particular](https://github.com/solvikit/diskmanager/security/advisories/new).
- Mais documentação, ferramentas utilizadas e seus autores: [README em inglês](../README.md).
- Erro na tradução? [Ajude a melhorá-la](../CONTRIBUTING.md).

## Licença

O DiskManager é software livre sob a **GPL-3.0-only** e é distribuído **sem nenhuma garantia**. Texto completo em [LICENSE](../LICENSE).
