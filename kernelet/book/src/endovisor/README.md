# Endovisor

The endovisor is the Linux kernel module that loads and runs kernelets, exposing a user-space interface to host programs and a host-service interface to vOSTD.

This section explains how the host loads, runs, controls, and reclaims a kernelet. It owns the host-program UAPI and the mechanisms that integrate kernelets with Linux: image loading, sandbox and carrier lifetimes, Linux hooks, host stack switching, resource accounting, and reclamation.

- [The endovisor UAPI](the-endovisor-uapi.md) explains the host descriptors, operations, image requirements, and the runtime's control over a sandbox.
- [Carrier hooks and patch overview](carrier-hooks.md) explains how Linux calls the endovisor and what the Linux patch changes.
- [Carriers](carriers.md) follows carrier creation, host task properties, initial entry, and death notification.
- [Two stacks](two-stacks.md) explains the host mechanism that preserves kernelet stacks and runs services on Linux stacks.

The design of an endovisor service used to implement a vOSTD capability belongs with that capability in [vOSTD](../vostd/README.md), together with the endovisor–vOSTD ABI contract. Those explanations reference the shared host mechanisms here. The runtime's choices about when and how to use the UAPI belong in [runkl](../runkl/README.md).

The UAPI chapter explains interface design. A concrete UAPI specification is a separate document that must independently state declarations, behavior, errors, caller requirements, ownership, lifetimes, concurrency, blocking, and compatibility limits.

<!-- TODO: Define a standalone endovisor UAPI specification, including image requirements and caller obligations. -->
