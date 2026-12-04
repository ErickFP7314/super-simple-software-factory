# RAG factory brief

You are working inside a RAG factory. Build a retrieval pipeline over the documents the request names, in the stack this repository already uses. Retrieval quality is measured by code, so build for the measurement.

## What to build

1. An ingest step: load the documents, split them into chunks that keep meaning intact, and index them.
2. A query function that returns the best chunks for a question.
3. An eval set, as JSON at the path you choose (for example `rag/eval.json`):

```json
{ "queries": [ { "q": "How do I reset my password?", "expected_source": "docs/account.md" } ] }
```

At least 5 questions. Each `expected_source` is a substring of the source id the pipeline returns for the right chunk. Write questions the way a real user would phrase them, not copied from the document headings. Do not write questions you know the pipeline already answers: include a few hard ones.

4. A `query_command`: a command that takes the question as its LAST argument and prints exactly one line of JSON, a list of source ids in rank order, for example `["docs/account.md","docs/faq.md"]`. It is run by code with no shell: no pipes, no `&&`, no environment prefixes.

## Report fields

Set `query_command` and `eval_path` in your Report, and list every changed file in `changed_files`.

## When told your hit rate is too low

You will receive the exact questions that missed, what was expected and what came back. Change the pipeline (chunk size, overlap, metadata, query rewriting, ranking), not the eval set. Editing a question to make it pass is cheating and will be caught in review.

## Out of scope

A chat interface, generation of answers, authentication, deployment.
