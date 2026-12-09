# How to read this book

**Building Kernelets on Linux** explains the design and implementation of the **kernelet**: a complete OS kernel that runs *inside* another kernel, and does so *safely*.

The book's main technical content is organized around three components: endovisor, vOSTD, and runkl. Introduction supplies the motivation and first example; Design supplies the system overview, a reading route across components, and system-wide material.

| Part | What it covers |
|---|---|
| [Introduction](introduction/README.md) | Motivation, terminology, and the Hello World kernel |
| [Design](design/README.md) | System overview, reading route, cross-component chapters, evaluation, and proposal history |
| [Endovisor](endovisor/README.md) | Host-program UAPI, image loading, sandbox and carrier management, and integration with Linux |
| [runkl](runkl/README.md) | User-space runtime design, CLI and OCI behavior, and configuration of host and guest resources |
| [vOSTD](vostd/README.md) | Rust API design, implementation and soundness, including the endovisor–vOSTD ABI and supporting host services |

[Design proposals](design/proposals/README.md) live within Design. They develop and review optimizations, alternatives, and new material. A proposal is not a promise about the accepted design or the implementation's behavior. Accepted proposals are incorporated into the relevant chapters and, where applicable, the implementation. Declined or withdrawn proposals remain available with the reasons for the decision.

Start with [Why a kernel of your own](introduction/why-a-kernel-of-your-own.md) for the motivation, then read [The first kernel we will run](introduction/the-first-kernel-we-will-run.md) before moving on to [System design](design/README.md). To suggest a change, read [Contributing a design proposal](design/proposals/README.md) and use the [proposal template](design/proposals/template.md). Each proposal's title and filename begin with its original submission date, such as `2026-10-27 Improve syscall performance` and `2026-10-27-improve-syscall-performance.md`.

To build and boot the example kernel, follow [Building and running](https://github.com/asterinas/kernelet-prototype/blob/main/kernelet/README.md#building-and-running).

## Design explanations and interface specifications

**Design explanations describe how and why the system works:** principles, tradeoffs, implementation mechanisms, and cooperation between components. They live with the component whose capability they explain. An end-to-end explanation of a vOSTD API includes the endovisor or Linux mechanisms needed to implement it; shared host mechanisms such as carrier creation and stack switching are described in Endovisor and referenced by their users.

**Interface specifications independently define the contract.** They state declarations, behavior, errors, caller requirements, ownership and lifetimes, concurrency and blocking rules, and compatibility limits, including binary layouts and calling conventions for ABIs. The endovisor UAPI specification belongs in Endovisor; the endovisor–vOSTD ABI and vOSTD Rust API specifications belong in vOSTD; runkl's CLI and OCI contracts belong in runkl. Each specification has one authoritative home shared by its callers and implementers.

The UAPI and ABI design chapters use selected details and simplified examples; moving them into a component section does not make them complete specifications. Design explanations reference concrete specifications where available. Specifications state required behavior themselves and link to design explanations only for background.

## Who this is for

The book assumes three things: what one operating-systems course teaches, the ability to read C, and a fair command of Rust. From the course you know what a process is, what virtual memory and a page table are, what a system call does, and what an interrupt and a context switch are, in the abstract.

It assumes nothing about the Linux source. Background knowledge beyond the course, whether about Linux, ELF, compiler behavior or processor details, is explained the first time it is needed in a **background box**. Each box begins with a subject and a topic, such as **Linux: control groups** or **ELF: relocations**. It explains the concept, the names used for it in the relevant code or format, and why it matters to the kernelet design.

<div class="background">

**Linux: control groups.** A control group is a set of tasks that Linux accounts and limits together. The host runtime puts a sandbox's carrier tasks in one group so that Linux can account for their resource use together.

</div>

If you already know a box's topic, you can continue with the main text. The same box style is used for every subject; the label tells you which background knowledge it introduces.

## Code excerpts

Source paths in code captions are relative to `kernelet/`. Design proposals may also show proposed code; they must distinguish it from code already in the implementation.

A caption under each excerpt names the file it comes from and, for a simplified excerpt, the functions it shows, like this:

*Simplified from `endovisor/switch.S`: `klet_switch`.*

The caption's first word says how the block differs from the file. "Simplified" means that logging, counters, error paths and comments have been cut so that the mechanism fits on the page. "Unchanged" means that the block is copied from the file verbatim.

## Reading the design

The [system design reading route](design/README.md#reading-route) follows the mechanisms in dependency order across the component directories. Read it after the introductory kernel walkthrough, or use a component's overview to find a particular API or mechanism.

## Conventions

The book uses the following conventions.

- A few words are used in exactly one sense throughout; the [introductory word table](introduction/why-a-kernel-of-your-own.md#the-words) collects the first of them, and the chapter named beside a word there defines it in full.
- Linux functions are linked to the version 6.12 source on `elixir.bootlin.com` the first time they are named, so that you can read the real code.
- Most figures are diagrams written as text in the page source; a few are drawings.
- Comparison sections, such as **Kata comparison**, focus on differences. When behavior is the same, state that briefly instead of repeating the shared behavior. Explain only the differences and their consequences, with source links where needed.
