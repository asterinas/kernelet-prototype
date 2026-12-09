# vOSTD mm

The memory subsystem implements guest address spaces, page tables, faults and access to memory through the host backend.

`CursorMut::copy_from` clones RAM frame references into a distinct destination space and applies the caller's permission operation to both spaces. It holds both cursor range locks and submits at most 64 maps or protections per synchronous Linux service. Holes remain empty; unreadable mappings use the existing withheld-set path. Permission changes are committed before the corresponding child maps, but the caller must still flush the source TLB and wait for direct-map readers before publishing the child. Each successfully installed mapping takes one frame reference, including a completed prefix if a later update fails.
