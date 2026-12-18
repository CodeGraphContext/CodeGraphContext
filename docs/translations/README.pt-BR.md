# 🏗️ CodeGraphContext (CGC)

**Transforme repositórios de código em um grafo que agentes de IA podem consultar.**

🌐 **Idiomas:**
- 🇬🇧 [English](../../README.md)
- 🇨🇳 [中文](README.zh-CN.md)
- 🇰🇷 [한국어](README.kor.md)
- 🇺🇦 [Українська](README.uk.md)
- 🇷🇺 [Русский](README.ru-RU.md)
- 🇯🇵 [日本語](README.ja.md)
- 🇮🇳 [தமிழ்](README.ta.md)
- 🇮🇳 [हिन्दी](README.hi.md)
- 🇪🇸 [Español (parcial)](README.es.md)
- 🇧🇷 [Português (Brasil)](README.pt-BR.md)

🌍 **Ajude a traduzir o CodeGraphContext para o seu idioma: abra uma [issue no GitHub](https://github.com/CodeGraphContext/CodeGraphContext/issues) e envie um pull request!**

<p align="center">
  <br>
  <b>Use grafos detalhados do código para dar contexto à IA.</b>
  <br><br>
  <a href="https://pypi.org/project/codegraphcontext/">
    <img src="https://img.shields.io/pypi/v/codegraphcontext?style=flat-square&logo=pypi" alt="Versão no PyPI">
  </a>
  <a href="https://pypi.org/project/codegraphcontext/">
    <img src="https://img.shields.io/pypi/dm/codegraphcontext?style=flat-square" alt="Downloads no PyPI">
  </a>
  <a href="../../LICENSE">
    <img src="https://img.shields.io/github/license/CodeGraphContext/CodeGraphContext?style=flat-square" alt="Licença">
  </a>
  <img src="https://img.shields.io/badge/MCP-Compatible-green?style=flat-square" alt="Compatível com MCP">
  <a href="https://discord.com/invite/dR4QY32uYQ">
    <img src="https://img.shields.io/discord/1421769154507309150?label=Discord&logo=discord&logoColor=white&style=flat-square">
  </a>
  <br><br>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext">
    <img src="https://img.shields.io/github/stars/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Estrelas">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/network/members">
    <img src="https://img.shields.io/github/forks/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Forks">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/issues">
    <img src="https://img.shields.io/github/issues-raw/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Issues">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/pulls">
    <img src="https://img.shields.io/github/issues-pr/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Pull requests">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/graphs/contributors">
    <img src="https://img.shields.io/github/contributors/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Colaboradores">
  </a>
<br><br>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/test.yml">
    <img src="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/test.yml/badge.svg" alt="Testes">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/e2e-tests.yml">
    <img src="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/e2e-tests.yml/badge.svg" alt="Testes de ponta a ponta">
  </a>
  <a href="https://cgc.codes/">
    <img src="https://img.shields.io/badge/website-up-brightgreen?style=flat-square" alt="Site">
  </a>
  <a href="https://codegraphcontext.github.io/">
    <img src="https://img.shields.io/badge/docs-GitHub%20Pages-blue?style=flat-square" alt="Documentação">
  </a>
  <a href="https://youtu.be/KYYSdxhg1xU">
    <img src="https://img.shields.io/badge/YouTube-Watch%20Demo-red?style=flat-square&logo=youtube" alt="Demonstração no YouTube">
  </a>
</p>


O CodeGraphContext indexa o código-fonte em um grafo de propriedades que representa arquivos, símbolos, chamadas, importações e relações de herança. Consulte o grafo pela **interface de linha de comando (CLI)**, conecte um assistente de IA via **MCP** ou use o **gateway HTTP** e o visualizador interativo de grafos.

[Site e ambiente de testes](https://cgc.codes/) · [Documentação](https://codegraphcontext.github.io/) · [Referência da CLI](../../docs/docs/reference/cli.md) · [Esquemas das ferramentas MCP](https://codegraphcontext.github.io/reference/mcp-catalog/) · [Solução de problemas](../../docs/docs/reference/troubleshooting.md)

## Navegação rápida

- [Início rápido](#início-rápido)
- [Como conectar um assistente de IA](#como-conectar-um-assistente-de-ia)
- [Recursos e fluxos de trabalho](#recursos-e-fluxos-de-trabalho)
- [Linguagens e formatos compatíveis](#linguagens-e-formatos-compatíveis)
- [Opções de banco de dados](#opções-de-banco-de-dados)
- [Indexação com SCIP (opcional)](#indexação-com-scip-opcional)
- [Pacotes portáteis](#pacotes-portáteis)
- [Visualização e API HTTP](#visualização-e-api-http)
- [Docker](#docker)
- [Desenvolvimento e contribuição](#desenvolvimento-e-contribuição)

## Início rápido

O suporte ao Relate e as regras de seleção do banco de dados descritas abaixo exigem o **CodeGraphContext 0.6.14 ou posterior**.
A versão 0.6.13 do PyPI não inclui o Relate. Se você usa uma versão anterior à 0.6.14, atualize-a.

Use **Python 3.10 ou posterior**. Com o ambiente virtual ativo, execute:

```bash
pip install --upgrade 'codegraphcontext>=0.6.14'
cgc version
cgc doctor

cd /path/to/your/project
cgc index .
cgc list
cgc stats
cgc find name main
cgc analyze callers main
```

Substitua `main` por um símbolo do seu projeto. Os comandos `codegraphcontext` e `cgc` são equivalentes. Para instalar a CLI em um ambiente isolado, use `pipx install codegraphcontext`; mesmo nessa instalação, o comando para iniciar o servidor MCP é `cgc mcp start`. Para uma execução avulsa, use `uvx codegraphcontext --help`. Consulte o [guia de instalação](../../docs/docs/getting-started/installation.md).

A instalação padrão inclui e seleciona o **Relate** no Windows e nos ambientes com Python 3.10 ou 3.11. No Linux e no macOS com Python 3.12 ou posterior, o padrão é o **FalkorDB Lite**, desde que esteja funcionando. Caso contrário, o CGC pode usar KuzuDB, LadybugDB ou um dos servidores configurados, conforme a disponibilidade. As escolhas de backend salvas e os contextos existentes mantêm o banco de dados anterior. Execute `cgc doctor` para verificar seu ambiente; consulte a [tabela de padrões](#opções-de-banco-de-dados) e as [regras de seleção](../../docs/docs/concepts/backends.md#selection-and-fallback-order).

Se o terminal não encontrar `cgc`, confira o ambiente ativo e seu diretório de scripts (`command -v cgc` no Linux/macOS ou `where cgc` no Prompt de Comando do Windows). Em uma IDE, talvez seja necessário informar o caminho absoluto do executável.

## Como conectar um assistente de IA

Inicie a configuração interativa do cliente:

```bash
cgc mcp setup
```

Normalmente, o próprio cliente inicia o servidor via stdio. O comando de inicialização é:

```bash
cgc mcp start
```

Se o cliente usar uma configuração `mcpServers` (como o Cursor ou o Claude Desktop), incorpore esta entrada à configuração existente:

```json
{
  "mcpServers": {
    "CodeGraphContext": {
      "command": "cgc",
      "args": ["mcp", "start"]
    }
  }
}
```

Se o cliente não encontrar a instalação, informe o caminho absoluto do executável em `command`. O VS Code e outros clientes podem usar esquemas de configuração diferentes. Consulte o [guia de configuração do MCP](../../docs/docs/getting-started/mcp-setup.md) para saber onde inserir a configuração. As credenciais do banco de dados só são necessárias se o backend selecionado usar um servidor que as exija.

Experimente estes pedidos no assistente conectado:

- “Indexe `/absolute/path/to/project`, aguarde o término da indexação e mostre as estatísticas do repositório.”
- “Encontre `process_payment` e mostre quem chama essa função diretamente neste repositório.”
- “Mostre a cadeia de chamadas de `main` até `save_record`.”
- “Monitore as alterações neste repositório.”

Receber um ID significa que a tarefa de indexação foi registrada, não que ela terminou. Consulte `check_job_status` até que a tarefa termine antes de consultar o grafo completo. O monitoramento de arquivos e as tarefas ficam vinculados à instância do servidor que os iniciou. Consulte os [fluxos de trabalho com MCP](../../docs/docs/reference/mcp.md) e os [esquemas de entrada gerados](https://codegraphcontext.github.io/reference/mcp-catalog/).

## Recursos e fluxos de trabalho

| Tarefa | Exemplo |
| --- | --- |
| Indexar ou atualizar o código-fonte | `cgc index .`, `cgc update .` |
| Buscar símbolos e trechos de código | `cgc find name MyClass`, `cgc find content payment` |
| Rastrear chamadas | `cgc analyze callers my_function`, `cgc analyze calls my_function` |
| Rastrear uma cadeia de chamadas | `cgc analyze chain main save_record` |
| Inspecionar importações ou relações de herança | `cgc analyze deps my_module`, `cgc analyze tree BaseController` |
| Analisar a complexidade ou identificar código potencialmente não utilizado | `cgc analyze complexity --threshold 10`, `cgc analyze dead-code` |
| Manter o índice atualizado | `cgc watch . --sync-on-start` |
| Gerar um relatório restrito ao repositório | `cgc report --repo . --output CGC_REPORT.md` |
| Exportar um diagrama | `cgc diagram . --format mermaid --output architecture.mmd` |
| Isolar espaços de trabalho | `cgc context create my-project`, `cgc index . --context my-project` |
| Importar esquemas de bancos de dados | `cgc datasource --help` |
| Explorar métricas de arquitetura | `cgc simulate --help` |

O comando `cgc watch` roda em primeiro plano. Para encerrá-lo, pressione **Ctrl+C no terminal em que ele está rodando**. Use `--poll` com montagens do tipo bind no Docker ou sistemas de arquivos de rede que não entregam os eventos nativos. Os comandos `cgc unwatch` e `cgc watching` não controlam outro processo da CLI. Clientes MCP usam `unwatch_directory` e `list_watched_paths` na instância do servidor que monitora os arquivos.

A extração de informações pelo Tree-sitter e a resolução de referências variam conforme a linguagem e a construção sintática. Algumas chamadas dinâmicas podem não ser resolvidas, e relações inferidas podem ser ambíguas. Uma função marcada como “código morto” é apenas uma candidata: não há chamadas a ela no índice. Confira o código-fonte e os testes antes de tirar conclusões. Consulte as [notas de operação](../../docs/docs/reference/mcp-operating-notes.md).

### Como ignorar arquivos

O CGC aplica as exclusões padrão e as regras de `.gitignore` e `.cgcignore`. Por exemplo, você pode colocar estas regras em um arquivo `.cgcignore` na raiz do repositório:

```gitignore
build/
dist/
node_modules/
.venv/
*.log
```

Arquivos de exclusão e configurações específicos de cada contexto também afetam o que é indexado. Consulte o [guia de indexação](../../docs/docs/guides/indexing.md).

## Linguagens e formatos compatíveis

O indexador em Python seleciona o analisador correspondente a cada uma destas linguagens e formatos:

| Linguagem / formato | Linguagem / formato | Linguagem / formato |
| --- | --- | --- |
| Python (incluindo notebooks Jupyter) | JavaScript | TypeScript |
| TSX | Java | C |
| C++ | C# | Go |
| Rust | Ruby | PHP |
| Swift | Kotlin | Dart |
| Perl | Lua | Scala |
| Haskell | Elixir | Emacs Lisp (`elisp`) |
| HTML | CSS | Svelte |
| Vue | Solidity | HCL (Terraform / Terragrunt) |

A extração de metadados de build também abrange o `pom.xml` do Maven e os arquivos de build do Gradle. O analisador que roda no navegador, no site do projeto, usa seu próprio conjunto de gramáticas WASM e não oferece todos os recursos de indexação da versão Python com SCIP. Consulte as [linguagens compatíveis e as orientações para adicionar outras](../../docs/docs/contributing_languages.md).

**HCL:** as extensões `.tf`, `.tfvars` e `.hcl` abrangem Terraform, OpenTofu e Terragrunt. Como HCL é declarativa,
o indexador registra blocos, variáveis e importações entre configurações, mas não registra chamadas de função.
Consulte os [detalhes do suporte a HCL](../../docs/docs/contributing_languages.md#hcl-limitations-v1).

**Solidity:** a análise de arquivos `.sol` usa o Tree-sitter por meio de `tree-sitter-language-pack` (sem SCIP). Há suporte a remapeamentos do Foundry, invocações de modificadores e `using Lib for T`. O indexador representa `emit` e `revert` com erro personalizado como relações `CALLS`. Consulte os [detalhes do suporte a Solidity](../../docs/docs/contributing_languages.md#solidity-limitations-v1).

**Kotlin:** o indexador registra as anotações de funções e classes como `decorators`, preservando
seus argumentos (por exemplo, `@Preview(showBackground = true)`). Assim, é possível usar
`exclude_decorated_with` em `find_dead_code` nos projetos Kotlin e Android para excluir, por exemplo,
funções anotadas com `Composable`, `Preview`, `Test` ou `Provides`. Como o filtro se aplica a funções,
as anotações de classe não influenciam o resultado. O indexador ainda não registra anotações de
interfaces, objetos, construtores, parâmetros ou propriedades.

---

## Opções de banco de dados

Instalações novas e novos contextos (globais, nomeados ou por repositório) usam os padrões abaixo, a menos que um backend já esteja configurado:

| Plataforma | Python 3.10 / 3.11 | Python 3.12+ |
| --- | --- | --- |
| Windows | **Relate** | **Relate** |
| Linux | **Relate** | **FalkorDB Lite** |
| macOS | **Relate** | **FalkorDB Lite** |

O Relate já vem na instalação padrão nas plataformas em que é o backend padrão. Para usá-lo no Linux ou no macOS com Python 3.12 ou posterior, execute `pip install 'codegraphcontext[relate]'`. Os contextos existentes e as escolhas explícitas já salvas, inclusive KuzuDB, são preservados. Mudar o padrão não migra um grafo existente.

| Backend | Identificador | Implantação e disponibilidade |
| --- | --- | --- |
| Relate | `relate` | Banco de grafos nativo com suporte a Cypher que roda no mesmo processo; padrão no Windows e no Python 3.10/3.11. Nos demais ambientes, está disponível pelo extra `relate`. |
| FalkorDB Lite | `falkordb` | Processo auxiliar local; normalmente é o padrão no Linux/macOS com Python 3.12 ou posterior quando há uma instalação funcional de `falkordblite`. |
| KuzuDB | `kuzudb` | Alternativa nativa local, selecionada explicitamente ou na falta de outro backend, desde que o driver esteja disponível. O CGC não a utiliza no macOS nem no Windows com Python 3.14 ou posterior. |
| LadybugDB | `ladybugdb` | Banco nativo local de grafos de propriedades. Pode ser escolhido explicitamente ou usado como alternativa quando o Kuzu não está disponível. |
| FalkorDB Remote | `falkordb-remote` | Servidor FalkorDB selecionado pelas configurações de host, porta, autenticação e grafo. |
| Neo4j | `neo4j` | Servidor Bolt. Configure uma instância existente ou execute `cgc neo4j setup`. |
| Nornic DB | `nornic` | Servidor Bolt compatível com Neo4j, configurado pelas opções `NORNIC_*`. |

Escolha o backend padrão com `cgc config db <identifier>`. Para usar outro backend só naquela execução, informe as opções globais antes do subcomando:

```bash
cgc --database relate --db-path ./code-graph index ./src
cgc --database relate --db-path ./code-graph analyze callers my_function
```

Cada banco usa seu próprio formato de armazenamento. Para transferir um grafo já indexado, use a [migração por pacote](../../docs/docs/guides/migrate-between-backends.md). O Relate armazena os dados em um diretório persistente, permite um processo de gravação com leituras simultâneas de snapshots e exige que o grafo caiba na memória. Consulte o [guia do Relate](../../docs/docs/guides/relate.md), o [exemplo de análise do impacto de mudanças](../../examples/relate_impact/README.md) e a [suíte reproduzível de medição de tempos dos bancos](../../benchmarks/databases/README.md). No KuzuDB e no LadybugDB, `CGC_EMBEDDED_BUFFER_POOL_MB` tem valor padrão de `4096` MiB; `0` usa o padrão da biblioteca. Essa opção controla a memória reservada ao *buffer pool* nativo, não a memória total do processo.

**Veja na prática:** a [demonstração narrada do Relate](https://codegraphcontext.github.io/guides/relate-hackathon/) rastreia uma função compartilhada no próprio código-fonte do CGC. O [guia rápido para avaliadores](../../examples/relate_hackathon/README.md) inclui o grafo nativo, as respostas MCP brutas e os comandos para reproduzir as verificações do código-fonte e da persistência sem uma chave de API de LLM.

Consulte os [backends de banco de dados](../../docs/docs/concepts/backends.md), a [configuração](../../docs/docs/reference/config.md) e os [contextos](../../docs/docs/guides/contexts.md) para conhecer as regras de seleção de alternativas, as chaves de configuração da conexão e os caminhos de armazenamento. O desempenho depende da carga de trabalho e do ambiente. A ordem dos backends na lista não indica velocidade.

## Indexação com SCIP (opcional)

Para habilitar a resolução de símbolos baseada no compilador nas linguagens compatíveis:

```bash
cgc config set SCIP_INDEXER true
cgc setup-scip
cgc index .
```

As ferramentas SCIP externas exigem a cadeia de ferramentas da respectiva linguagem. Para C e C++, o `scip-clang` precisa de um `compile_commands.json` real (gerado, por exemplo, pelo CMake com `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` ou pelo [Bear](https://github.com/rizsotto/Bear)). O CGC também procura esse arquivo em `build/` e `cmake-build-*/`. Se não o encontrar, emite um aviso e passa a usar o Tree-sitter. Para C#, usa-se o `scip-dotnet`, com os requisitos habituais de restauração de dependências de `.csproj` e `.sln`. O uso de SCIP independe do backend de grafos. Consulte o [guia de indexação](../../docs/docs/guides/indexing.md).

## Pacotes portáteis

Compartilhe ou carregue um grafo indexado sem precisar analisar o código-fonte novamente:

```bash
cgc bundle export my-project.cgc --repo /path/to/project
cgc bundle inspect my-project.cgc
cgc bundle verify my-project.cgc
cgc bundle import my-project.cgc

cgc registry list
cgc registry search flask
# Use a name returned by the registry:
cgc bundle load flask
```

Por padrão, a importação adiciona os dados ao grafo ativo. A opção `--clear` substitui os dados existentes e pede confirmação; use `--yes` somente se a intenção for realmente substituí-los. Consulte `cgc bundle --help` para saber como verificar pacotes, assiná-los com HMAC, criptografá-los com senha, comparar versões, mesclar pacotes e migrar dados. A disponibilidade e a data de atualização dos pacotes públicos dependem do registro. Não há garantia de uma frequência de atualização nem de um tempo fixo de carregamento.

Consulte as opções disponíveis no [guia de pacotes](../../docs/docs/guides/bundles.md) e explore o [catálogo de pacotes públicos](https://cgc.codes/#bundle-registry).

## Visualização e API HTTP

```bash
# Local interactive viewer (default: http://127.0.0.1:8000)
cgc visualize --repo /path/to/project

# Visualize results from a specific query
cgc analyze calls my_function --viz

# HTTP gateway, REST bridge, and MCP Streamable HTTP
cgc api start --host 127.0.0.1 --port 8080
```

O visualizador local e o gateway HTTP são servidores separados. Se os dois estiverem em execução, escolha portas diferentes. O gateway expõe `/docs`, `/health` e `/api/v1/mcp`. A opção `CGC_API_KEY` ativa a autenticação por chave de API. Consulte o [guia de visualização](../../docs/docs/guides/visualization.md) e a [referência da API HTTP](../../docs/docs/reference/api.md).

O [ambiente de testes na web](https://cgc.codes/explore) permite inspecionar código ou pacotes enviados sem precisar instalar o Python. A análise no navegador e os pacotes gerados no servidor oferecem recursos diferentes. Consulte o [guia do ambiente de testes](../../docs/docs/guides/playground.md).

### Saída opcional em GCF

```bash
pip install "codegraphcontext[gcf]"
CGC_OUTPUT_FORMAT=gcf cgc mcp start
```

Isso ativa a serialização em GCF das respostas das ferramentas via stdio. O JSON continua sendo o padrão e também é usado quando o codificador opcional não está disponível. A economia varia conforme a resposta; as respostas HTTP usam JSON.

## Docker

Para preservar a montagem do código-fonte e a configuração do grafo entre as execuções:

```bash
docker run --rm \
  -v "$(pwd):/workspace" \
  -v cgc-data:/home/cgc/.codegraphcontext \
  codegraphcontext/codegraphcontext:latest cgc index .

docker run --rm \
  -v "$(pwd):/workspace" \
  -v cgc-data:/home/cgc/.codegraphcontext \
  codegraphcontext/codegraphcontext:latest cgc list
```

O serviço do Compose se chama `codegraphcontext`. Consulte o [guia do Docker](../../docs/DOCKER.md) para ver os perfis do Compose, as configurações de conexão com o servidor, o transporte MCP e as tags das imagens.

## Desenvolvimento e contribuição

```bash
git clone https://github.com/CodeGraphContext/CodeGraphContext.git
cd CodeGraphContext
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cgc --help
```

No PowerShell do Windows, ative o ambiente com `.venv\Scripts\Activate.ps1`. Consulte as [orientações para contribuir](../../.github/CONTRIBUTING.md), o [guia do código-fonte](../../docs/docs/guides/onboarding-codebase.md), as [instruções de teste](../../docs/TESTING.md) e as [instruções para atualizar a documentação](../../docs/UPDATING_DOCS.md).

A comunidade mantém as traduções, que podem estar defasadas em relação ao README em inglês. O cabeçalho da documentação indica a versão usada como referência. Para conferir a versão instalada, execute `cgc version`; para ver a versão publicada, consulte o [PyPI](https://pypi.org/project/codegraphcontext/).

## Mantenedor e comunidade

Projeto criado e mantido por **Shashank Shekhar Singh**.

- [GitHub](https://github.com/Shashankss1205) · [LinkedIn](https://www.linkedin.com/in/shashank-shekhar-singh-a67282228/) · [E-mail](mailto:shashankshekharsingh1205@gmail.com)
- [Discord](https://discord.com/invite/dR4QY32uYQ) · [Issues](https://github.com/CodeGraphContext/CodeGraphContext/issues) · [Vídeo de demonstração](https://youtu.be/KYYSdxhg1xU)
- [Roteiro do projeto](../../docs/docs/roadmap.md) · [Licença MIT](../../LICENSE)
