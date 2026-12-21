# Release readiness

Before approval, run the target test suite and review its results, assess local
latency against the agreed SLA under the documented workload, verify that the
target baseline and database backups are appropriate, and review the final
generated files. Testing and documentation replay nodes do not execute tests.
Static replay does not regenerate code after architecture edits. Rejecting this
gate rolls the entire target directory back to the orchestrator snapshot.
