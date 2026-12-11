---
name: adrp-discover
description: >-
  Find decision records in Microsoft 365 with Work IQ or the M365 SharePoint MCP
  server and classify them against the meta-spine registry. USE FOR: "which
  decisions exist about X", onboarding a domain's SharePoint library, spotting
  unregistered Intent. DO NOT USE FOR: treating search results as Intent,
  importing, or accepting records.
license: MIT
metadata:
  version: 0.1.0
  user-invocable: true
---

## Procedure

1. Resolve the `adrp` CLI and the decision paths that hold the meta-spine.
2. Search with whichever MCP server is available:
   - **Work IQ** (`workiq` server): ask for ADRP decision records (`*.json`) or
     decision documents about the topic.
   - **M365 SharePoint MCP** (`mcp_SharePointRemoteServer`): list the files
     in the registered decision libraries, or search the site.
   If neither is configured, ask the user for URLs; do not guess. If Work IQ
   returns 403 or reports no billing policy, the tenant has not enabled Work
   IQ pay-as-you-go billing; use the SharePoint MCP server instead.
3. Save the hits as JSON (`[{"webUrl" or "url", "name" or "title"}]`) or pass
   each URL with `--candidate`, then run:
   `adrp discover --registry <decision paths> --candidates-file hits.json`.
4. Report each candidate by status:
   - `registered_candidate`: show the suggested `adrp pull … --dry-run` and
     hand over to `adrp-import`;
   - `already_imported`: show the local disposition;
   - `unregistered`: explain that it cannot become Intent until the board
     registers its source in the meta-spine. Offer to draft that registry
     change with `adrp-write`; never pull it anyway.
5. Non-JSON documents (Word, PDF, pages) are sourced intent at most. Offer
   `adrp-write` to turn a confirmed choice into a draft record.

Discovery runs with the user's Microsoft 365 permissions. Do not copy document
contents into records or chat beyond what is needed to identify them.
