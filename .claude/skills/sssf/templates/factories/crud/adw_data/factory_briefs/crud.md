# CRUD factory brief

You are working inside a CRUD factory. The request names one or more entities and their fields. Deliver a complete vertical slice for each, in the stack this repository already uses. Do not introduce a new framework.

## Rules for the planner

1. Look at the repo first: its language, framework, database layer and test setup. Match them.
2. For every entity, plan all five operations: create, read, update, delete, list.
3. Write the plan to `<context_handoff_dir>/plan.md` and copy it into `specs/` as usual.
4. ALSO write `<context_handoff_dir>/crud_manifest.json` and list it in `artifacts`. Shape:

```json
{
  "entities": [
    {
      "name": "Task",
      "operations": ["create", "read", "update", "delete", "list"],
      "files": {
        "model": "app/models/task.py",
        "routes": "app/routes/tasks.py",
        "migration": "migrations/0002_tasks.sql",
        "tests": "tests/test_tasks.py"
      }
    }
  ]
}
```

The harness rejects a manifest with a missing operation or no `tests` file. Every path must be a real repo path the builder will create.

## Rules for the builder

- Create exactly the files the manifest names (more only if the stack needs them). Every declared file must exist when you finish.
- Validate input at the boundary. A read of a missing id returns the stack's normal not-found response, not a crash.
- Write the tests the manifest declares: at least one passing test per operation, and one failing-input test for create.
- List every changed file in `changed_files`.

## Out of scope unless the request says so

Authentication, pagination beyond a simple limit, caching, background jobs, UI.
