# context-foundation

An independent retrieval foundation that helps AI agents find relevant evidence
in large codebases and design documents.

`context-foundation` complements tools such as cxxref: cxxref can identify
precise C++ references, while this project aims to discover relevant passages
from natural-language questions. It is not intended to replace reference
analysis.

日本語の説明(目的・導入・使い方)は [readme-ja.md](readme-ja.md) にあります。

## How it was built

1. **Define the scope and evaluation.** Select a corpus and prepare 20–30
   representative questions. Annotate the relevant files and line ranges for
   each question, then record results from the existing search workflow,
   including task time and answer quality.
2. **Build retrieval only.** Ingest code and documents and return ranked
   passages with file paths, line ranges, and supporting text. Preserve
   syntactic units when chunking code and use document headings as chunk
   boundaries. Compare keyword and semantic retrieval before committing to an
   embedding model or vector database.
3. **Provide a read-only agent interface.** Expose retrieval to the agent
   without giving it anything else to do. Leave answer generation and code
   changes to the agent. Every build re-chunks changed files; embeddings of
   unchanged passages are reused from the previous index.
4. **Compare with the existing workflow.** Run the same questions against
   the existing workflow (grep and file reads) and with this tool added.
   Evaluate evidence found in the top results, answer correctness, task time,
   search latency, and index creation and update costs. The comparison is
   made on public C++ game engines (Godot and O3DE); this project does not
   evaluate on private codebases.

## Target surfaces

The first targets are **GitHub Copilot CLI** and the **GitHub Copilot app**
(the desktop app, which is built on the CLI and uses the skills and MCP
servers configured for it). Visual Studio Code comes later: the MCP server
is the piece meant for it, but it has not been tried there.

The repository is a Copilot plugin (`plugin.json`, Agent Plugins 1.0) and a
plugin marketplace of its own (`.github/plugin/marketplace.json`):

```text
copilot plugin marketplace add noxitro/context-foundation
copilot plugin install context-foundation@context-foundation
```

The plugin adds a read-only **MCP server** with `search` and `status`, a
**session-start hook** that tells the agent to search before grepping, only in
workspaces that have an index, and (since version 0.6.0) a **postToolUse hook**
that notes when a tool touches another folder with its own index, so the
agent searches that index. The plugin works only where you have built an
index: in a workspace without one it shows the agent no tools and no
instructions, and never suggests building an index (since 0.8.12). When the
MCP tools are not available, the session-start hook gives the agent the
command line for the same search. (Up to 0.8.10 a skill, `context-search`,
did that; 0.8.12 removed it, because a skill is offered to the model in
every workspace, with or without an index.) A Copilot CLI
**extension** adds one slash command, `/context-find`, that the user types,
that takes no arguments, and that runs without calling the model, so it
uses no tokens. It opens a search page (in a canvas, or in the browser; on
its settings view while setup or the index is missing), and the settings
view does the rest with buttons and a progress bar: it installs the Python
dependencies (CPU or GPU build on Windows), registers the folder of an
embedding model already on the PC (it never downloads the model), builds or
updates the index, and changes the searched folders. The page opens even
before setup and before the first index. Since 0.8.5, a "getting started"
box at the top of the settings view says what to do next (since 0.8.8 as
one short note instead of a list of steps); when the
model is missing, the page shows its source, licence and size with the
download command to copy, and the first search view offers example
questions to try. (Extensions are experimental in
Copilot CLI and load after `/settings experimental on`. Up to 0.7 the same
work was done by `/context-setup` and `/context-index`, which asked in
dialogs; 0.8.0 removed them.) Python dependencies (about 200 MB) and
the embedding model (about 490 MB) live outside the plugin, in a per-user
folder. The page (or
`python -I ctxf.py setup`)
installs the Python dependencies once. It does not install the embedding
model: the model is open-source software from outside PyPI (Hugging Face),
and whether it may be used depends on the user's environment (licence,
terms of use, network). Setup only reports that the model is not installed,
with its source and licence; after checking, the user runs
`python -I ctxf.py model download` themselves. If the model is already on
the PC, `python -I ctxf.py model use "<folder>"` checks that folder and
remembers it for every workspace instead. Up to 0.8.1 a second skill,
`context-search-setup`, walked the user through setup in the session; 0.8.2
removed it, because a skill runs through the model and spends tokens, while
the `/context-find` page does the same without the model.
Without the model, search is
keyword-only. With these, everything from installing
the plugin (`/plugin install`) to building the index can be done inside a
Copilot CLI session.
Until version 0.2 the skill was the default; why the MCP server replaced it
is in [docs/copilot.md](docs/copilot.md).

Create an index without a configuration file with
`ctxf index --workspace <workspace> <source-folder>...`; settings are stored
inside `.cf/index.db`. Later `index`, `search`, and `status` calls find that
index from the current directory upward. Use `--config <folder>` to select a
specific index, or `--reconfigure` with `index` options to change its saved
settings. Existing `.cf/config.toml` workspaces remain supported; run
`ctxf migrate --config <workspace>` to back up the TOML file and move its
settings into the index. Given a folder, `--config` looks for
`<folder>/.cf/config.toml` and `<folder>/.cf/index.db` first, then for
`<folder>/config.toml` and `<folder>/index.db` (a `.cf` folder passed
directly); before 0.6.0 the order was the reverse.

An index belongs to the folder that holds its `.cf`; no folder name has a
special meaning. Since version 0.6.0 the MCP tools appear only when the
workspace (or a parent) has an index. Version 0.5 also showed them when only
`external` held indexes, and had a `references` tool; both were removed
without a compatibility mode. For MCP searches in referenced repositories,
pass one path as `directory` or several as `directories`. Each uses the
nearest `.cf/index.db` or legacy `.cf/config.toml` from that directory upward.
Only the selected indexes are searched; missing ones are reported, not built
automatically. Without either argument, search uses the session workspace
index. In a workspace without an index, the MCP tools do not appear; use the
`search --config <folder>` from the command line instead.

The postToolUse hook (`ctxf.py path-hint --mcp`, `timeoutSec` 5) reads the
path-like arguments of each tool call (`path`, `paths`, `file_path`, `root`,
`directory`, `command` and a few more; never file contents or search
patterns), walks up from each path to the nearest `.cf/index.db`, and, for an
index other than the workspace's own, appends one sentence to the tool result:
search that folder (MCP `directory` when the tools are shown, otherwise the
command line with `--config`). Each index is noted at most once per session; the
record is a set of empty files under `path-hint` in the per-user folder, and
records older than seven days are removed when a new session's record is
created. URLs and UNC or device paths
(including `//depot/...`) are dropped without touching the file system.
Nothing is noted before setup, when `CF_CONFIG` is set, or with
`CF_PATH_HINT=0`. Things to know: the hook starts the launcher on every tool
call, which took about 70 to 150 ms per start on the development PC; paths
inside shell commands can be missed; the note only comes after the agent
first touches the folder, is not repeated if the conversation is compacted,
and sends the folder path (absolute when outside the workspace) to the model;
when the note spells out the command (in a workspace without an index), it
also carries the absolute path of the index folder (even one inside the
workspace) and of the plugin's `ctxf.py`; a `.cf` that came with a fetched
repository is suggested too. That a postToolUse hook's `additionalContext` is
appended to the tool result was observed in Copilot CLI 1.0.115 session logs
from earlier sessions, and
`toolArgs` arrives as a JSON string in older and as an object in newer
Copilot CLI versions. An end-to-end run of the new hook in Copilot CLI, whether
the hook input `cwd` always equals the session folder, and the behaviour on
timeout have not been verified.

`ctxf references <parent> [question...]` (command line only since 0.6.0)
lists the immediate children of a parent folder that must be given, and adds
optional keyword hints for choosing among their own indexes. It does not load
vectors, build indexes, or access a VCS; unmatched indexes may still be
relevant. Links in `.cf` or its configuration and index paths are not read,
and an index that resolves outside its `.cf` is reported, not read.
A retained index can be built with
`ctxf index --snapshot --revision <revision>`. It is not automatically updated,
and search results are explicitly identified as unverified index-time content
even when the source is absent. Replacing it requires `--replace-snapshot`;
restore the entire source first, since an index made from a partial checkout
omits the remaining files. A pending snapshot or an index whose metadata cannot
be read is also protected until replacement is explicitly requested. Use a
commit or changelist rather than just a moving branch name when the original
version must be restored. Retrieving the source is left to the user or agent;
no VCS commands are run by the tool.

How to install either way, the first-time setup, and what was verified are in
[docs/copilot.md](docs/copilot.md).

### Search page for people (since 0.7.0)

A search page lets a person (not the agent) search the same index, read the
passages, and open a hit in VS Code at its line. It is a small HTTP server
(`ctxf ui`) that listens on 127.0.0.1 only, needs a token that is new every
time it starts, never calls the model, and never writes to the index.

| Where | How to open it |
| --- | --- |
| Copilot CLI | `/context-find` opens the canvas "コード検索" (Code search), or brings the open one to the front; type the question in the page. It takes no arguments |
| GitHub Copilot app | Command palette (Ctrl+Shift+P) → Canvases → "コード検索", or `/context-find` once the session has started |
| Without Copilot | Double-click `search-ui.bat` (asks for the workspace), or run `ctxf ui` |

Page layout (since 0.8.8): the search box is at the top, with the search
method (Combined = hybrid, Keyword, Meaning = semantic) at its right end.
Results are grouped by file, each hit shown as its line number and
declaration; selecting one shows the passage on the right (under the row on
a narrow page), with "Open in VS Code" and a copy button above it. When the
index has two or more folders, the right end of the line above the results
narrows the search to some of them.

Index status (since 0.7.3): the settings button at the top right shows the
settings view ("検索に戻る", Back to search, at the top left returns). It
lists, in one column, the index (status, when it was built, file and
passage counts), the folders that are searched, the embedding model
(whether it is usable, which model, what computes the index) and the setup
on this PC. Details such as the last automatic update, where things are
kept and versions open under each section's "詳しく" (Details); an
automatic update that failed or stopped partway is shown without opening
them. In the
GitHub Copilot app the canvas "コード検索の設定" opens the same view. While the index is
being rewritten (the automatic update at session start, or a build started
from the page), both views show a progress bar under the header: what
is running, the percentage and the time left.

Index freshness (since 0.8.7): when files changed since the index was
built, the line above the results says how many (for example
"索引の後に変わったファイル 3 件"). Clicking it opens the settings view,
where "更新する" (Update) refreshes the index. It compares only sizes and
modified times, never the contents (the same check as the automatic update
at session start). The count runs in the background when the page opens,
and again every five minutes while the page is watched.

Build and update the index from the page (since 0.7.4): the settings view
has buttons for it. "更新する" (Update) rereads only the files that changed,
"すべて作り直す" (Rebuild everything) asks once before it starts, and
"フォルダを変える" (Change folders) lets you tick the folders, review what
will be added and removed, and then update. A build started here can be
stopped with "止める" (Stop); the previous index stays usable. If a build
ends partway on its own, for example because the PC ran out of memory, the
settings view says so and names the log file. The page also opens in a
workspace that has no index yet and starts on "索引を作る" (Build the index)
with the top-level folders ticked. The build runs in its own process, so it
continues if you close the page or quit Copilot. If the page
says it cannot read the index, delete or rename the index file (`index.db`
in the `.cf` folder): the page goes back to "索引を作る" within a few
seconds and you can build it again from there (since 0.8.1).

Setup and the model folder from the page (since 0.7.5): the page opens even
before this PC is set up. It then shows only "この PC の用意" (Setup on
this PC): choose CPU or GPU (Windows) and press "用意を始める" (Start setup).
Progress shows under the header, and when setup is done the same URL turns into
the normal page. After that, the settings view shows the state of the setup
and, under its "詳しく" (Details), can swap the CPU and GPU packages, and "モデルのフォルダを指定する"
(Set the model folder) checks a model folder you already have on this PC
and remembers it for every workspace. The page never downloads a model.

Since 0.8.0 the page is the only way to do these from inside Copilot: the
`/context-index` and `/context-setup` commands and their dialogs are gone.
From a terminal, `ctxf.py setup`, `ctxf.py model use` and `ctxf.py index`
work as before.

What was checked by hand, on 0.7 (other behaviour is not claimed; 0.8.2
removed the question argument):

- Copilot CLI 1.0.118 with `--experimental`: `/context-find <question>` opened
  the canvas as a separate CLI window with the question filled in and its
  results shown. Quitting the CLI also stopped the server.
- GitHub Copilot app 1.6.2: the palette entry opened the page in a panel. A
  slash command typed as the first input of a new session did not reach the
  extension and went to the model, so open it from the palette, or type
  `/context-find` after the session has started.
- The app starts a session in a new git worktree by default when the folder
  is a git repository. `.cf` (the index) is not committed, so the worktree has
  no index; start the session directly in the folder that has the index
  (turn off "New worktree").
- Both canvases load the page as a top-level navigation (not an iframe).

The command is named `/context-find` because the app listed the former skill
`context-search` as `/context-search` and then did not list an extension
command with the same name. The server stops when Copilot exits, or after
30 minutes without use. The token-bearing URL is not written to the session
messages when the page opens in the canvas or the browser; it is shown once,
for opening by hand, only when neither works. Setting `CF_UI_TRACE=1` makes
the server write one line per request to standard error (method, path,
status and where the request came from; never the question or the token).

### Repositories with no local source (Perforce and similar)

A tool that reads files straight from a server, such as a remote-access tool
for a Perforce depot, keeps no synced copy on the PC. That tool (outside this
repository) relays the search: it keeps an index-only folder per application
(for example `dev\cf\AppA\.cf`) and calls this tool from the command line.
context-foundation never runs a VCS command; reading the depot, exporting
files and deleting them are the relaying tool's job.

1. Export the application's code and documents to `dev\cf\AppA\` for a while.
2. Build a retained index. No folder is given, so the whole of `dev\cf\AppA`
   is indexed (`.cf` is not):
   `ctxf index --workspace dev\cf\AppA --snapshot --revision "//depot/AppA/...@123"`
3. Delete the exported files, keeping only `.cf`.

To update, export every file again, then run
`ctxf index --workspace dev\cf\AppA --snapshot --replace-snapshot --revision "//depot/AppA/...@456"`
and delete the files. Exporting only some files makes an index of only those
files. Without `--replace-snapshot` the retained index is not overwritten.
Put the changelist in `--revision`; the string is recorded as given and not
checked. The default exclusions still apply; add `--no-embed` for a
keyword-only index. The `.cf` folder can be copied elsewhere and still
searched.

Search with `ctxf search --config dev\cf\AppA --format json "<question>"`
(`--config` also accepts the `.cf` folder itself). The source need not exist;
passages carry their index-time text. Fields the relaying tool uses:
`passages[].source_id` (here the folder name, `AppA`), `passages[].path`
(relative to the application root, `/`-separated), `passages[].start_line`
and `end_line` (index-time lines), `passages[].text` (index-time text),
`index.revision` (the string given with `--revision`), `index.snapshot`
(`true`), and `notes`. Source root paths (`roots`) are not part of the JSON.
To map a passage to the depot, take the part of `index.revision` before
`...` and append `path`, then the changelist after `@`:
`//depot/AppA/...@456` and `Source/Net/PacketQueue.cpp` give
`//depot/AppA/Source/Net/PacketQueue.cpp@456`, lines `start_line` to
`end_line`. The mapping is the relaying tool's choice; this tool does not know
the revision format.

To choose among dozens of applications, run
`ctxf references dev\cf "<question>" --format json`. It returns `parent`,
`offset`, `limit` (default 20), `total` (immediate child folders, not
counting names that start with `.`), `next_offset` (`null` at the end) and
`entries` in name order, each with `directory` (absolute), `state`
(`indexed`, `not_indexed`, `not_built` or `error`), and for indexed folders
`snapshot`, `revision` (may be empty) and `created_at`; `matched` when a
question is given; `hints` (`source_id`, `path`, `detail`) from a keyword
search (top two); and `error` for `error`. Without `--format` it prints English
text for an agent, folders with hints first, at most 30 per page.

Keep in mind: an index holds the source text, so do not distribute the
index-only folders, do not put them in a cloud-synced folder, and keep `.cf`
out of version control; delete the exported files after indexing; put the
changelist in the revision; and check the depot at that revision before
relying on current contents. This flow (build, delete, search, re-export and
replace, search, `references`) is covered by `tests/test_remote_vcs.py` and
was also run by hand with `--no-embed`.

## Evaluation requirements

The evaluation data format is described in
[`docs/evaluation-data-spec.md`](docs/evaluation-data-spec.md). Set measurable
success thresholds before running the comparison. The provisional thresholds
are: at least one relevant passage in the top five for 80% of questions; an
acceptable answer for at least 80% of questions; quality no lower than the
existing workflow with at least 20% lower median task time or cost; and p95
search latency of no more than three seconds. Measure index creation and
update cost, but set a hard limit after the corpus and workflow are
understood. These thresholds are an initial decision gate, not a statistical
claim.

The retrieval tool keeps source content local: indexing and embedding run on
the local machine and nothing is sent to an external service. Only setup
(packages from PyPI) and `model download` (model files from Hugging Face)
use the network, and only when you start them. The tool turns off the usage
records that onnxruntime sends to its vendor by default, and Windows Error
Reporting for its own processes. An agent that uses the tool is a separate
matter. The passages it reads, like the files it opens, go to the model
provider the agent host is configured with. Decide
which provider may receive a private corpus before running agents on it.
When a source root lies outside the workspace folder, its absolute path
(which may contain your user name) appears in the `roots:` line of every
search result and in `status`, so it reaches the model too.

Create the `.cf` folder yourself. If a fetched repository comes with a
`.cf` folder, delete it and build your own: the configuration can point at
folders outside the workspace (source roots, a model folder, a glossary).

Keep the questions, annotations, paths, and search results of a private
corpus out of this public repository. The specification uses generic field
names and placeholders only. Two sets of cases are committed here: the one
under `tests/fixtures`, for a synthetic corpus written for the tests, and the
worked example under [`examples/o3de`](examples/o3de/README.md), for a public
open-source corpus. The example holds questions and the locations of their
answers, not source text.

## Scope boundaries

This tool does not include:

- Replacing precise C++ reference analysis such as cxxref
- A production service shared across multiple repositories
- Training a custom model
- An organization-wide service with access-control management
- A dependency on Git: a Perforce workspace or a plain folder is indexed the
  same way

## Repository layout

| Path | Contents |
| --- | --- |
| `src/context_foundation` | The tool: ingest, chunking, index, search, evaluation, MCP server |
| `plugin.json`, `.github/plugin`, `com.github.copilot` | The Copilot plugin, its marketplace entry, the hooks (session start and after each tool call), and the `/context-find` extension |
| `ctxf.py` | Launcher (standard library only): finds the Python environment and runs the tool; `setup` prepares it |
| `bench` | Runs the agent methods with Copilot CLI and records the results |
| `tests` | Tests and a small synthetic corpus (C++, C#, Markdown) |
| `examples/o3de` | Worked evaluation example on a public C++ game engine: questions, answer locations, measured results |
| `examples/godot` | A second worked example on another public C++ engine (Godot 4.7.2): 32 questions and answer locations, with the steps for comparing the language-server (clangd) and Serena methods |
| `docs` | Evaluation specification, design notes, Copilot setup, comparison runbook |
| `CHANGELOG.md` | Changes per version and what to do after updating |
| `*.bat` | Double-click entry points for Windows |

## Status

The tool (version 0.4) is past the proof-of-concept stage: it installs as a
Copilot plugin, sets itself up and builds its index from inside a Copilot CLI
session, and has been compared with the existing workflow on two public C++
game engines. It provides:

- the evaluation data format, schemas and validation;
- ingest, syntax-aware chunking for C, C++ and C# and heading-based chunking
  for Markdown, keyword, semantic and hybrid search over a single SQLite
  file;
- incremental index updates that reuse the embeddings of unchanged passages
  (the passages match a full rebuild; on a public codebase the vectors and the
  top-10 rankings matched too, though bit-exact vectors are not guaranteed);
- hybrid search merges the two result lists by rank for code, and by
  weighted score (at most two leading passages per file) when most of the
  searched passages are documents;
- a glossary that adds English terms to a Japanese-only question before
  searching (a built-in one for general terms and one per workspace);
- passages without content (an include block, namespace braces, forward
  declarations) are kept out of the semantic ranking;
- the Copilot plugin and marketplace (MCP server and hooks),
  `/context-find` (the search page, with setup and indexing in its settings
  view) in Copilot CLI, and registration from a local clone;
- an evaluation runner for the retrieval-only methods and a runner for the
  agent methods.

### When to use it

Use it while you do not yet know where to look; once you know the place or
the name, move on to grep and reading files. In one task that usually means
the first one or two searches.

| Moment | Advice |
| --- | --- |
| Right after reading a design document, to find its implementation | Use it (about 30% less time on O3DE) |
| Before writing code, to look for a similar implementation | Use it (about 20% less time on O3DE) |
| Entering an unfamiliar area with only a description in Japanese | Use it; the gain is in answer quality, not time. Questions in English showed no consistent gain |
| The identifier, file name or error text is known | grep is enough; the agent usually starts with it by itself |
| Listing every use of a symbol (a rename, or impact before a removal) | Do not use it: it returns top passages only. Use grep or a reference index |
| Finding code written moments ago | Do not use it: the index is as old as its last update |

The figures compare version 0.4.9 with grep only on O3DE, with three to nine
questions per row, so read them as directions, not sizes; the current version
has not been measured again. Details are in
[docs/production.md](docs/production.md) (in Japanese).

### Validation on public C++ game engines

The agent with this tool (the current form: an MCP server and a session-start
hint, since version 0.3) was compared with the same agent using grep and file
reads only, on held-out questions, three runs per question, with Copilot CLI
and Claude Haiku 5.5 (answers graded by AI against answer points fixed
beforehand; 80% acceptable answers is the threshold):

| Engine | Acceptable answers (this tool / grep only) | Median time | Median cost | Verdict |
| --- | --- | --- | --- | --- |
| Godot (29 questions, version 0.3) | 93.1% / 88.5% (reviewed key) | 35% lower | 32% lower | Meets the thresholds |
| O3DE (27 questions, version 0.4.9) | 95.1% / 90.1% | 12% lower | 14% lower | Quality holds; time and cost about a tenth lower |

- On O3DE, version 0.4.7 cut time and cost by about a third, but it more
  often answered from the returned passages without opening the file, and
  missed a related point nearby (77.8% acceptable answers). Version 0.4.9
  lists the other functions of the same file next to the top passages and
  asks the agent to check related code before answering. Answer quality is
  no longer below grep, and most of the time and cost gain is given back:
  answer quality comes first (see [examples/o3de](examples/o3de/README.md)).
  The figures come from runs interleaved with grep in the same time window;
  a comparison with grep answers from another day gave 4% and 3% lower, so
  these figures move from day to day.
- Godot has not been measured again with version 0.4.9. A run stopped after
  nine questions (not graded) showed no gain in time or cost, so expect less
  than the table says.
- Version 0.5.1 rewrote the texts sent to the agent on every call (the
  session-start hint, the MCP server instructions and the tool descriptions).
  Both rows above were measured with the texts before that rewrite; the
  rewritten texts have not been measured again.
- On O3DE, a harder set of 40 questions was also written, where a full answer
  must name the lower layer, the callee or the other variant (questions and
  answer points written and checked by AI; not yet reviewed by a person).
  Version 0.4.9 leans above grep there too: 82.5% against 72.5% with Claude
  Sonnet 5.5 (time 10% and cost 11% lower), and 90.0% against 85.0% with
  Haiku when Claude Code is the agent instead of Copilot CLI. The 95%
  interval of the difference excludes zero for a count of the expected
  identifiers in the answer, not for the AI grade. A better search hit rate
  (the granite embedding model) and a language server (clangd) given as a
  tool did not improve the answers ([docs/benchmarks.md](docs/benchmarks.md),
  in Japanese).
- On Godot, the answer key as written beforehand puts both methods below 80%
  (75.9% and 74.7%); a review of the key made after the results, by reviewers
  who had not seen them, gives the figures above, and is the one taken for
  the verdict. An earlier form (the skill, up to version 0.2) showed no gain
  on either engine.
- Searching alone, with the question as the query, does not meet its
  threshold: a relevant passage is in the top five for 50% (Godot) and 54%
  (O3DE) of questions. Search latency is well within the three-second
  threshold, including on part of a larger engine codebase that is not
  public (245,457 passages).
- The evaluation is limited to public C++ engines, which the model partly
  remembers (an advantage for grep), mostly to one model (Claude Haiku 5.5;
  the harder set also with Sonnet 5.5), and to AI grading.
  Private codebases are not evaluated by this project.

What has been measured so far, and what has not, is listed in
[docs/benchmarks.md](docs/benchmarks.md) (in Japanese).

Version 0.4.0 hardens the tool for production use (safety of the workspace
configuration, ingest rules, resuming an interrupted build, an output that
fits its budget, clearer setup failures). The changes, and what to do
after updating, are in [CHANGELOG.md](CHANGELOG.md) (in Japanese). They were
run by hand on Windows with Python 3.13; other systems and Python versions
are covered by the CI tests (and the tests were also run on Ubuntu under WSL
with Python 3.12), and version 0.4.0 has not been tried in Copilot yet.
Version 0.4.1 adds `/context-index`. Version 0.4.2 fixes it for Copilot CLI
1.0.113, which did not load it. In Copilot CLI 1.0.113 and 1.0.112 on
Windows, building and rebuilding the index worked with no model calls.
Version 0.4.3 adds `/context-setup`; in Copilot CLI 1.0.114 on Windows, the
setup and the first index worked from inside one session with no model
calls. Version 0.4.4 lets the first `/context-index` without folders show a
checklist of the workspace's folders to pick from. Version 0.4.7 stops the
MCP server from offering its tools in workspaces without an index. Neither
command was tried in the app. Version 0.4.9 adds the related-code
change described above. Versions 0.4.19 and 0.4.21 turn `/context-setup` and
`/context-index` into dialogs that take no arguments (tried in Copilot CLI
1.0.115 on Windows). Version 0.8.0 removes both commands: the search page
opened by `/context-find` does their work (not yet tried in Copilot CLI or
the app; covered by the smoke test).

How to run it in production (setup, configuration, operation, limits) is in
[docs/production.md](docs/production.md) (in Japanese).

## Supported environments

| | Supported | Verified |
| --- | --- | --- |
| OS | Windows; the Python part also runs on Linux (the `.bat` files are for Windows) | Windows 11 by hand; Windows and Ubuntu in CI |
| Python | 3.11 to 3.14 (onnxruntime has no build for 3.15 yet) | 3.13 by hand; 3.11, 3.12, 3.13 and 3.14 in CI |
| Agent host | GitHub Copilot CLI and the Copilot app | Copilot CLI 1.0.112 (up to version 0.3); the search page in Copilot CLI 1.0.118 and the app 1.6.2 (in its 0.7 form, see above; the 0.8 form has not been tried in either yet) |

The plugin starts its MCP server and hook with a command named `python`,
which must be on `PATH`. Systems that only have `python3` need a `python`
command as well. Setup,
troubleshooting, what is stored where and how to remove it are in
[docs/copilot.md](docs/copilot.md) (in Japanese).

Setup installs the Python packages with pip, so `HTTPS_PROXY` and
`PIP_INDEX_URL` (a PyPI mirror) apply. On a PC without internet access,
download the packages on a connected PC with the same OS and Python version
(`pip download -d <wheels> <the dependencies in pyproject.toml>`), copy the
folder, and run setup with `PIP_NO_INDEX=1` and `PIP_FIND_LINKS=<wheels>`.
The model folder can be copied from another PC; the runtime virtual
environment cannot, because it records the path of its base Python.

## Reporting problems

Open an issue at <https://github.com/noxitro/context-foundation/issues>, with
the output of `python -I <plugin folder>/ctxf.py where` and the tool version.
The `where` output contains absolute paths (your user name, the workspace
folder); mask them before posting. Never paste source code, search results,
indexes or evaluation questions from a private corpus into an issue: issues
are public. Use the synthetic corpus under `tests/fixtures` or public code to
reproduce a problem. For a problem that could leak secrets, do not describe it
in an issue; use the repository's Security tab to report it privately, or open
an issue that only says you have something to report privately.

On the worked example for a public C++ game engine
([`examples/o3de`](examples/o3de/README.md)), the retrieval-only methods do
not reach the provisional threshold: the default hybrid search has a relevant
passage in the top five for 54% of the held-out questions, and for 22% of
the questions that describe behaviour without naming an identifier. On this
example, the correctness of answers written by an agent that uses the search
has not been measured.
