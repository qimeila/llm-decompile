# Vendored Solidity templates

These templates replace well-known protocol/library patterns instead of asking
the LLM to recreate them from TAC.

- `vendor/solady/ReentrancyGuardTransient.sol`: Solady MIT source, guard slot
  `0x8000000000ab143c06`. Generated contracts use the equivalent inline
  `nonReentrant` modifier in `apps/worker/stages/aggregate.py`.
- `vendor/openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol`: OpenZeppelin Contracts 4.7.0 MIT
  reference for EIP-1967 proxy behavior.
- `vendor/eip/`: EIP-1167 and EIP-2535 reference shells.

Only exact/identifiable matches are used; unknown patterns remain on the LLM
path. Template versions and licenses are recorded in
`packages/core/templates/registry.py` and emitted in task logs.
