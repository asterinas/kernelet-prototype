# Kernelet development conventions

## Test environments

- Check whether the current environment is a container before running development builds or tests. Inside a container, use the current development environment by default; otherwise, use the pinned, published Kernelet development image. Use a specific published development image when explicitly requested or required by the test workflow.
- Test jobs that use a development image may pull it, but must never build or publish it, including when a pull fails.
- When a test needs a different development image, submit a dedicated image PR to build and publish a new version first. Once that version is available from the registry, update the test's image reference and run the tests against it.

## Scripts and directory documentation

- Give every script a `--help` option that prints usage and exits before starting work.
- Keep a `README.md` in every project directory, describing its files and how they are used.

## Repository and book structure

- These instructions apply within `kernelet/`. References below to the repository root, root Makefile, and code-caption paths mean this directory; run commands here or use `make -C kernelet <target>` from the enclosing repository. The publishing workflow lives at `../.github/workflows/kernelet-book-pages.yml`.
- `book/` contains the mdBook source, assets, and tools; `asterinas/`, `endovisor/`, `runkl/`, and `vostd/` contain the main components. Shared instructions and build shortcuts stay at the repository root.
- The book is titled **Building Kernelets on Linux**. Its top-level sections are **Introduction**, **Design**, **Endovisor**, **runkl**, and **vOSTD**, with **Design Proposals** nested under Design.
- `book/src/introduction/` introduces kernelets through their motivation, terminology, and the Hello World kernel. The main technical content is organized under `book/src/endovisor/`, `book/src/vostd/`, and `book/src/runkl/`. Each directory owns design explanations and separate interface specifications within the boundaries below.
- `book/src/endovisor/` owns the host-program UAPI, image loading, sandbox and carrier management, and integration with Linux, including carrier hooks, host stacks, accounting, and resource reclamation. Explain the mechanisms by which Linux hosts and controls a kernelet here.
- `book/src/vostd/` owns vOSTD's Rust API design, implementation mechanisms, and soundness arguments, together with the endovisor services and shared state that implement those capabilities. The endovisor–vOSTD ABI design and its separate specification belong here as the contract between both components. Keep an API's end-to-end explanation together even when part of its implementation is in endovisor or Linux; CPU-local storage and virtual interrupts follow this rule.
- `book/src/runkl/` owns the user-space runtime's design, CLI and OCI behavior, lifecycle, process organization, and configuration of host and guest resources. Explain how the runtime uses endovisor interfaces here; define the UAPI itself in `endovisor/` and guest execution services in `vostd/`.
- Choose a chapter's directory by the capability or contract it explains, rather than by source-file location or the mere presence of Linux code. Describe shared host mechanisms once under `endovisor/` and link to them from vOSTD's API explanations. Give each interface specification one authoritative home and link to it from its callers.
- `book/src/design/` owns the system overview, the cross-component reading route, system-wide evaluation, and proposal history. Existing chapters that need splitting remain there until that split is explicitly requested. A chapter may move as a whole when it fits one component's boundary; moving it does not authorize splitting it or rewriting its technical content. Repair links, reading references, and published-page redirects when moving chapters.
- Proposed changes live in `book/src/design/proposals/`, using the guide and template there. New accepted design explanations belong under their owning component; multi-component proposals may remain together in the proposal directory.
- Each proposal's filename starts with its original submission date: `YYYY-MM-DD-descriptive-title.md`. Its heading and table-of-contents label start with the same date followed by the title. Keep that date when revising the proposal.
- A proposal's status distinguishes discussion from acceptance. When accepted, integrate the agreed changes into the relevant design or component chapters and the implementation where applicable; retain the proposal and decision rationale as history.
- Code-caption paths such as `endovisor/image.c` are relative to the repository root. Label proposed code separately from excerpts of existing implementation.
- Run book commands from `book/`, or use the root Makefile's shortcuts. Generated HTML belongs in `book/build/`, never alongside the book source.

## Design explanations and interface specifications

- Follow the distinction documented in [How to read this book](book/src/README.md#design-explanations-and-interface-specifications). Design explanations describe principles, tradeoffs, mechanisms, and cooperation within their owning component. Concrete specifications and API references are separate documents that independently define interface contracts.
- A component specification must state the contract explicitly: declarations, behavior, errors, caller requirements, ownership and lifetimes, concurrency and blocking rules, and compatibility limits as applicable. Check it against the implementation and confirmed requirements; identify unsupported or unresolved behavior.
- Do not use a design chapter, a simplified excerpt, or a link to either as a substitute for a specification. Design chapters should reference the concrete specifications; specifications may link back only for explanatory background, not to supply required behavior.
- For an unwritten section, keep at most a one- or two-sentence HTML TODO comment in its README describing its intended content. Do not add visible pending-status notices or lists of work to be done. Writing a concrete specification is a separate task from moving or indexing design chapters.

## Background knowledge in the book

- Introduce background beyond the assumed operating-systems course and C/Rust knowledge at its first use in a background box. This applies to Linux, ELF, compilers, processor architecture, and other subjects.
- Use `<div class="background">` with blank lines around the Markdown content and before the closing `</div>`.
- Begin with a bold label in the form `**Subject: topic.**`, such as `**Linux: control groups.**` or `**ELF: relocations.**`. Use the same visual style for every subject.
- Explain the concept, the terminology used in the relevant source or format, and its relevance to the design. Keep the box focused on the knowledge needed at that point.
- Use the bold label instead of a chapter subsection heading for the background explanation. Keep the main argument and implementation requirements in the surrounding text.

## C comments

These conventions apply to all C comments in source files, headers, and
the book's C code excerpts. The basic principle is to model documentation prose on Rust documentation comments. More specifically,

- Prefer `//` to block comments, including short field annotations.
- Begin with a concise, complete summary sentence describing the documented item.
  - Short comments beside fields needn’t be complete sentences:
- Follow the summary with the details needed to understand the item.
- Group related information into paragraphs separated by an empty `//` line.
- Group related paragraphs under a section.
- Wrap identifiers, types, field names, error constants, paths, and code expressions in backticks within comments.
- Use semantic line breaks: start each sentence on a new line, and split long sentences at clause or phrase boundaries. Keep closely related words together rather than wrapping mechanically at a fixed width.
  - Limit the use of semantic line breaks in source code; documentation such as README and Markdown files do not follow semantic line breaks. 

## Ioctl definitions

Apply the general C comment conventions to every ioctl in the UAPI header
and keep the book's excerpts consistent with that header.

- Begin with a summary of the operation,
  such as “The ioctl for doing sth.”
- Document the arguments, behavior, constraints, return value, and relevant errors.
  Explain privilege requirements under `// # Security` when applicable.

## C code excerpts in the book

- Keep excerpts labeled “Unchanged” verbatim with their source, including comments. Use C code fences for C declarations, even though the comments follow Rust's style.
- Run `make check` and `make build` after updating the book and its source excerpts.
