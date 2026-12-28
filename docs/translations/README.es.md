# 🏗️ CodeGraphContext (CGC)

**Convierte repositorios de código en un grafo que los agentes de IA pueden consultar.**

🌐 **Idiomas**
- 🇬🇧 [English](../../README.md)
- 🇨🇳 [中文](README.zh-CN.md)
- 🇰🇷 [한국어](README.kor.md)
- 🇺🇦 [Українська](README.uk.md)
- 🇷🇺 [Русский](README.ru-RU.md)
- 🇯🇵 [日本語](README.ja.md)
- 🇮🇳 [தமிழ்](README.ta.md)
- 🇮🇳 [हिन्दी](README.hi.md)
- 🇪🇸 **Español**
- 🇧🇷 [Português (Brasil)](README.pt-BR.md)

🌍 **Para traducir CodeGraphContext a tu idioma, abre una [incidencia](https://github.com/CodeGraphContext/CodeGraphContext/issues) y envía una solicitud de cambios.**

<p align="center">
  <br>
  <b>Conecta el grafo de tu código con el contexto de tu asistente de IA.</b>
  <br><br>
  <a href="https://pypi.org/project/codegraphcontext/">
    <img src="https://img.shields.io/pypi/v/codegraphcontext?style=flat-square&logo=pypi" alt="PyPI Version">
  </a>
  <a href="https://pypi.org/project/codegraphcontext/">
    <img src="https://img.shields.io/pypi/dm/codegraphcontext?style=flat-square" alt="PyPI Downloads">
  </a>
  <a href="../../LICENSE">
    <img src="https://img.shields.io/github/license/CodeGraphContext/CodeGraphContext?style=flat-square" alt="License">
  </a>
  <img src="https://img.shields.io/badge/MCP-Compatible-green?style=flat-square" alt="MCP Compatible">
  <a href="https://discord.com/invite/dR4QY32uYQ">
    <img src="https://img.shields.io/discord/1421769154507309150?label=Discord&logo=discord&logoColor=white&style=flat-square">
  </a>
  <br><br>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext">
    <img src="https://img.shields.io/github/stars/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Stars">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/network/members">
    <img src="https://img.shields.io/github/forks/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Forks">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/issues">
    <img src="https://img.shields.io/github/issues-raw/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Issues">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/pulls">
    <img src="https://img.shields.io/github/issues-pr/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="PRs">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/graphs/contributors">
    <img src="https://img.shields.io/github/contributors/CodeGraphContext/CodeGraphContext?style=flat-square&logo=github" alt="Contributors">
  </a>
<br><br>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/test.yml">
    <img src="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/test.yml/badge.svg" alt="Tests">
  </a>
  <a href="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/e2e-tests.yml">
    <img src="https://github.com/CodeGraphContext/CodeGraphContext/actions/workflows/e2e-tests.yml/badge.svg" alt="E2E Tests">
  </a>
  <a href="https://cgc.codes/">
    <img src="https://img.shields.io/badge/website-up-brightgreen?style=flat-square" alt="Website">
  </a>
  <a href="https://codegraphcontext.github.io/">
    <img src="https://img.shields.io/badge/docs-GitHub%20Pages-blue?style=flat-square" alt="Docs">
  </a>
  <a href="https://youtu.be/KYYSdxhg1xU">
    <img src="https://img.shields.io/badge/YouTube-Watch%20Demo-red?style=flat-square&logo=youtube" alt="YouTube Demo">
  </a>
</p>

CodeGraphContext organiza el código fuente en un grafo de propiedades que relaciona archivos, símbolos, llamadas, importaciones y herencia. Puedes consultarlo desde la **línea de comandos**, conectar un asistente de IA mediante **MCP** o usar el **servidor HTTP** y el visor interactivo.

[Sitio web y entorno de pruebas](https://cgc.codes/) · [Documentación](https://codegraphcontext.github.io/) · [Referencia de la CLI](../docs/reference/cli.md) · [Esquemas de las herramientas MCP](https://codegraphcontext.github.io/reference/mcp-catalog/) · [Solución de problemas](../docs/reference/troubleshooting.md)

## Índice

- [Inicio rápido](#inicio-rápido)
- [Conectar un asistente de IA](#conectar-un-asistente-de-ia)
- [Funciones y flujos de trabajo](#funciones-y-flujos-de-trabajo)
- [Lenguajes y formatos compatibles](#lenguajes-y-formatos-compatibles)
- [Opciones de bases de datos](#opciones-de-bases-de-datos)
- [Indexación opcional con SCIP](#indexación-opcional-con-scip)
- [Paquetes portátiles](#paquetes-portátiles)
- [Visualización y API HTTP](#visualización-y-api-http)
- [Docker](#docker)
- [Desarrollo y contribuciones](#desarrollo-y-contribuciones)

## Inicio rápido

La compatibilidad con Relate y la selección automática de motores que se describe aquí requieren **CodeGraphContext 0.6.14 o posterior**. Si utilizas la versión 0.6.13 de PyPI o una anterior, actualízala.

Activa un entorno virtual con **Python 3.10 o posterior** y ejecuta los siguientes comandos.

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

Sustituye `main` por un símbolo de tu proyecto. `codegraphcontext` y `cgc` son equivalentes. Para instalar la CLI de forma aislada, usa `pipx install codegraphcontext`. El servidor MCP se inicia igualmente con `cgc mcp start`. Para una ejecución puntual, prueba `uvx codegraphcontext --help`. Consulta la [guía de instalación](../docs/getting-started/installation.md).

La instalación estándar incluye y selecciona **Relate** en Windows y en Python 3.10 y 3.11. En Linux y macOS con Python 3.12 o posterior, el motor predeterminado es **FalkorDB Lite** si está disponible. Las alternativas incluyen KuzuDB, LadybugDB y los servidores configurados. Los contextos existentes conservan su motor. Usa `cgc doctor` para comprobar el entorno y consulta la [tabla de motores](#opciones-de-bases-de-datos) y las [reglas de selección](../docs/concepts/backends.md#selection-and-fallback-order).

Si la terminal no encuentra `cgc`, comprueba el entorno activo y el directorio de ejecutables con `command -v cgc` en Linux o macOS, o con `where cgc` en el símbolo del sistema de Windows. Algunos editores necesitan la ruta absoluta.

## Conectar un asistente de IA

Ejecuta el asistente de configuración del cliente.

```bash
cgc mcp setup
```

El cliente suele iniciar automáticamente el servidor por entrada y salida estándar con este comando.

```bash
cgc mcp start
```

En clientes que admitan `mcpServers`, como Cursor o Claude Desktop, incorpora esta entrada a la configuración existente.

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

Si el cliente no encuentra la instalación, indica la ruta absoluta en `command`. VS Code y otros clientes pueden utilizar esquemas distintos. Consulta la [guía de configuración de MCP](../docs/getting-started/mcp-setup.md). Solo necesitas credenciales de base de datos si el servidor elegido las exige.

Prueba estas peticiones en tu asistente conectado.

- «Indexa `/ruta/absoluta/al/proyecto`, espera a que termine y muestra las estadísticas del repositorio».
- «Busca `process_payment` y muestra qué funciones la llaman directamente en este repositorio».
- «Traza la cadena de llamadas desde `main` hasta `save_record`».
- «Supervisa este repositorio para detectar cambios».

El identificador de una tarea confirma su recepción. Comprueba que haya terminado con `check_job_status` antes de consultar el grafo. Cada tarea y cada proceso de supervisión pertenecen al servidor que los inició. Consulta los [flujos de trabajo de MCP](../docs/reference/mcp.md) y los [esquemas de entrada](https://codegraphcontext.github.io/reference/mcp-catalog/).

## Funciones y flujos de trabajo

| Tarea | Ejemplo |
| --- | --- |
| Indexar o actualizar el código | `cgc index .`, `cgc update .` |
| Buscar símbolos y texto | `cgc find name MyClass`, `cgc find content payment` |
| Ver quién llama a una función y a quién llama esta | `cgc analyze callers my_function`, `cgc analyze calls my_function` |
| Seguir una cadena de llamadas | `cgc analyze chain main save_record` |
| Consultar importaciones o herencia | `cgc analyze deps my_module`, `cgc analyze tree BaseController` |
| Revisar la complejidad y el posible código sin uso | `cgc analyze complexity --threshold 10`, `cgc analyze dead-code` |
| Mantener actualizado el índice | `cgc watch . --sync-on-start` |
| Generar un informe del repositorio | `cgc report --repo . --output CGC_REPORT.md` |
| Exportar un diagrama | `cgc diagram . --format mermaid --output architecture.mmd` |
| Aislar espacios de trabajo | `cgc context create my-project`, `cgc index . --context my-project` |
| Incorporar esquemas de bases de datos | `cgc datasource --help` |
| Explorar métricas de arquitectura | `cgc simulate --help` |

`cgc watch` se ejecuta en primer plano. Pulsa **Ctrl+C en la misma terminal** para detenerlo. Usa `--poll` en volúmenes de Docker o sistemas de archivos de red si no recibes eventos nativos. `cgc unwatch` y `cgc watching` no controlan procesos independientes de la CLI. En MCP, usa `unwatch_directory` y `list_watched_paths` en el servidor correspondiente.

La extracción mediante Tree-sitter y la resolución de referencias dependen del lenguaje y la construcción sintáctica. Algunas llamadas dinámicas quedan sin resolver y las relaciones inferidas pueden ser ambiguas. Si una función figura como posible código sin uso, el índice no contiene llamadas a ella. Verifícalo con el código y las pruebas. Consulta las [notas de uso](../docs/reference/mcp-operating-notes.md).

### Excluir archivos

CGC aplica las exclusiones predeterminadas y las reglas de `.gitignore` y `.cgcignore`. Puedes añadir estas reglas a un archivo `.cgcignore` en la raíz del repositorio.

```gitignore
build/
dist/
node_modules/
.venv/
*.log
```

La configuración y los archivos de exclusión del contexto también influyen en el alcance. Consulta la [guía de indexación](../docs/guides/indexing.md).

## Lenguajes y formatos compatibles

Los siguientes analizadores forman parte del proceso de indexación de Python.

| Lenguaje o formato | Lenguaje o formato | Lenguaje o formato |
| --- | --- | --- |
| Python (incluidos los cuadernos Jupyter) | JavaScript | TypeScript |
| TSX | Java | C |
| C++ | C# | Go |
| Rust | Ruby | PHP |
| Swift | Kotlin | Dart |
| Perl | Lua | Scala |
| Haskell | Elixir | Emacs Lisp (`elisp`) |
| HTML | CSS | Svelte |
| Vue | Solidity | HCL (Terraform / Terragrunt) |

CGC también extrae metadatos de `pom.xml` de Maven y de los archivos de compilación de Gradle. El analizador del navegador usa sus propias gramáticas WASM y ofrece un subconjunto de la indexación con Python y SCIP. Consulta la [guía de lenguajes y extensiones](../docs/contributing_languages.md).

**HCL** admite `.tf`, `.tfvars` y `.hcl` de Terraform, OpenTofu y Terragrunt. El grafo registra bloques, variables e importaciones entre configuraciones, sin llamadas a funciones. Consulta la [cobertura de HCL](../docs/contributing_languages.md#hcl-limitations-v1).

**Solidity** usa Tree-sitter para `.sol` mediante `tree-sitter-language-pack`, sin SCIP. Reconoce las reasignaciones de Foundry, los modificadores y `using Lib for T`. Registra `emit` y los errores personalizados de `revert` como relaciones `CALLS`. Consulta la [cobertura de Solidity](../docs/contributing_languages.md#solidity-limitations-v1).

**Kotlin** conserva las anotaciones y sus argumentos, como `@Preview(showBackground = true)`, en `decorators` de funciones y clases. En Android puedes usar `exclude_decorated_with` de `find_dead_code` para excluir funciones con `Composable`, `Preview`, `Test` o `Provides`. Las anotaciones de clase no afectan a ese filtro. Todavía no se registran las anotaciones de interfaces, objetos, constructores, parámetros y propiedades.

## Opciones de bases de datos

Las instalaciones nuevas y los contextos nuevos, ya sean globales, con nombre o por repositorio, usan estos valores si no has elegido otro motor.

| Plataforma | Python 3.10 y 3.11 | Python 3.12 o posterior |
| --- | --- | --- |
| Windows | **Relate** | **Relate** |
| Linux | **Relate** | **FalkorDB Lite** |
| macOS | **Relate** | **FalkorDB Lite** |

Relate se incluye en la instalación estándar donde es el motor predeterminado. En Linux o macOS con Python 3.12 o posterior puedes instalarlo con `pip install 'codegraphcontext[relate]'`. Los contextos existentes y las preferencias guardadas, incluido KuzuDB, se conservan. Cambiar el motor predeterminado no migra los grafos existentes.

| Motor | Identificador | Disponibilidad |
| --- | --- | --- |
| Relate | `relate` | Motor Cypher nativo en el mismo proceso. Predeterminado en Windows y Python 3.10 y 3.11. Opcional en otros entornos mediante el extra `relate`. |
| FalkorDB Lite | `falkordb` | Proceso local. Es la opción habitual en Linux y macOS con Python 3.12 o posterior si `falkordblite` funciona. |
| KuzuDB | `kuzudb` | Alternativa local donde esté disponible el controlador. CGC lo excluye en macOS y Windows con Python 3.14 o posterior. |
| LadybugDB | `ladybugdb` | Grafo de propiedades local. Se puede elegir expresamente o usar cuando Kuzu no esté disponible. |
| FalkorDB Remote | `falkordb-remote` | Servidor FalkorDB con parámetros de host, puerto, autenticación y grafo. |
| Neo4j | `neo4j` | Servidor Bolt. Configura una instancia existente o ejecuta `cgc neo4j setup`. |
| Nornic DB | `nornic` | Servidor Bolt compatible con Neo4j, configurado mediante `NORNIC_*`. |

Para seleccionar un motor predeterminado, usa `cgc config db <identificador>`. Para cambiarlo en una sola ejecución, indica las opciones globales antes del comando.

```bash
cgc --database relate --db-path ./code-graph index ./src
cgc --database relate --db-path ./code-graph analyze callers my_function
```

Cada motor usa su propio formato de almacenamiento. Para trasladar el grafo, consulta la [migración mediante paquetes](../docs/guides/migrate-between-backends.md). Relate guarda los datos en un directorio persistente, admite un escritor y varias instantáneas simultáneas de solo lectura y requiere que el grafo quepa en memoria. Consulta la [guía de Relate](../docs/guides/relate.md), el [ejemplo de análisis de impacto](../../examples/relate_impact/README.md) y las [pruebas reproducibles de rendimiento](../../benchmarks/databases/README.md). En KuzuDB y LadybugDB, `CGC_EMBEDDED_BUFFER_POOL_MB` reserva por defecto `4096` MiB para el búfer nativo. El valor `0` usa la configuración de la biblioteca. El consumo total del proceso puede ser mayor.

La [demostración narrada de Relate](https://codegraphcontext.github.io/guides/relate-hackathon/) sigue una función compartida en el código de CGC. La [guía de reproducción](../../examples/relate_hackathon/README.md) incluye el grafo nativo, las respuestas MCP originales y los comandos para comprobar el código y la persistencia sin una clave de API de un modelo de lenguaje.

Consulta la [comparación de motores](../docs/concepts/backends.md), la [configuración](../docs/reference/config.md) y los [contextos](../docs/guides/contexts.md) para conocer las alternativas, las claves de conexión y las rutas de almacenamiento. El rendimiento depende de la carga y del entorno.

## Indexación opcional con SCIP

Para resolver símbolos con ayuda del compilador en los lenguajes compatibles, ejecuta estos comandos.

```bash
cgc config set SCIP_INDEXER true
cgc setup-scip
cgc index .
```

Cada herramienta SCIP requiere las herramientas de su lenguaje. C y C++ usan `scip-clang` con un archivo `compile_commands.json` real. Puedes generarlo con CMake y `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON` o con [Bear](https://github.com/rizsotto/Bear). CGC también lo busca en `build/` y `cmake-build-*/`. Si no lo encuentra, muestra un aviso y recurre a Tree-sitter. C# usa `scip-dotnet` y requiere la restauración habitual de `.csproj` o `.sln`. La selección de SCIP es independiente del motor. Consulta la [guía de indexación](../docs/guides/indexing.md).

## Paquetes portátiles

Comparte o carga un grafo ya indexado sin volver a analizar el código.

```bash
cgc bundle export my-project.cgc --repo /path/to/project
cgc bundle inspect my-project.cgc
cgc bundle verify my-project.cgc
cgc bundle import my-project.cgc

cgc registry list
cgc registry search flask
# Usa uno de los nombres del registro
cgc bundle load flask
```

La importación añade datos al grafo activo. La opción `--clear` sustituye los datos existentes y pide confirmación. Usa `--yes` solo si quieres reemplazarlos. Con `cgc bundle --help` puedes consultar las opciones de verificación, firma HMAC, cifrado con contraseña, comparación, fusión y migración. La disponibilidad y la antigüedad de los paquetes públicos dependen del registro. No hay un calendario fijo de actualización ni un tiempo de carga garantizado.

Consulta la [guía de paquetes](../docs/guides/bundles.md) y el [catálogo público](https://cgc.codes/#bundle-registry).

## Visualización y API HTTP

```bash
# Visor interactivo local (por defecto en http://127.0.0.1:8000)
cgc visualize --repo /path/to/project

# Visualiza los resultados de una consulta concreta
cgc analyze calls my_function --viz

# Puerta de enlace HTTP, puente REST y MCP Streamable HTTP
cgc api start --host 127.0.0.1 --port 8080
```

El visor local y la puerta de enlace HTTP son servidores independientes. Si ejecutas ambos, usa puertos distintos. La puerta de enlace expone `/docs`, `/health` y `/api/v1/mcp`. Configura `CGC_API_KEY` para activar la autenticación mediante clave de API. Consulta la [guía de visualización](../docs/guides/visualization.md) y la [referencia de la API HTTP](../docs/reference/api.md).

El [entorno de pruebas web](https://cgc.codes/explore) permite examinar código o paquetes sin instalar Python. La [guía del entorno de pruebas](../docs/guides/playground.md) explica las diferencias entre el análisis en el navegador y los paquetes generados en el servidor.

### Salida opcional en GCF

```bash
pip install "codegraphcontext[gcf]"
CGC_OUTPUT_FORMAT=gcf cgc mcp start
```

Esta configuración activa la serialización GCF para las respuestas de las herramientas por entrada y salida estándar. JSON sigue siendo el formato predeterminado y se utiliza si el codificador opcional no está disponible. El ahorro varía según la respuesta. Las respuestas HTTP usan JSON.

## Docker

Monta el código fuente y conserva la configuración del grafo entre ejecuciones.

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

El servicio de Compose se llama `codegraphcontext`. Consulta la [guía de Docker](../DOCKER.md) para conocer los perfiles de Compose, las conexiones a servidores, el transporte MCP y las etiquetas de imagen.

## Desarrollo y contribuciones

```bash
git clone https://github.com/CodeGraphContext/CodeGraphContext.git
cd CodeGraphContext
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cgc --help
```

En Windows PowerShell, activa el entorno con `.venv\Scripts\Activate.ps1`. Consulta la [guía de contribución](../../.github/CONTRIBUTING.md), el [recorrido por el código](../docs/guides/onboarding-codebase.md), las [pruebas](../TESTING.md) y la [actualización de la documentación](../UPDATING_DOCS.md).

La comunidad mantiene las traducciones, que pueden tardar en reflejar los cambios de la [versión en inglés](../../README.md). El encabezado de la documentación indica su versión de origen. Consulta tu versión instalada con `cgc version` y la última versión publicada en [PyPI](https://pypi.org/project/codegraphcontext/).

## Mantenimiento y comunidad

**Shashank Shekhar Singh** creó el proyecto y se encarga de su mantenimiento.

- [GitHub](https://github.com/Shashankss1205) · [LinkedIn](https://www.linkedin.com/in/shashank-shekhar-singh-a67282228/) · [Correo electrónico](mailto:shashankshekharsingh1205@gmail.com)
- [Discord](https://discord.com/invite/dR4QY32uYQ) · [Incidencias](https://github.com/CodeGraphContext/CodeGraphContext/issues) · [Vídeo de demostración](https://youtu.be/KYYSdxhg1xU)
- [Hoja de ruta](../docs/roadmap.md) · [Licencia MIT](../../LICENSE)
