# Release readiness

Verify test results, configuration and baseline hashes before approval.
To demonstrate downstream re-execution, edit the requirements artifact on
disk now, then approve. The next requirements and architecture gates require
approval again. Static replay will not adapt code to changed requirements.
Rejecting approval restores the entire target snapshot.
