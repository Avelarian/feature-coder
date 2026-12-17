---
spec_id: "001"
title: "Family bank core: auth and transactions"
status: "draft"
---

# Spec 001 — Family bank core: auth and transactions

## Context

fambank is a small web app for families to track shared finances. Parents
register an account, log in, and record income/expense transactions. The
backend is Rust (hexagonal architecture) backed by Postgres; the frontend is
Angular.

## Functional requirements

1. **Users and authentication.** A user registers with email + password. The
   backend issues a JWT on login. Passwords are stored hashed (never plain).
2. **Transactions.** An authenticated user can create a transaction
   (amount, category, note, date, type: income|expense) and list their own
   transactions, newest first.
3. **Frontend.** Angular app with a login page and a transactions page
   (list + create form). The JWT is kept in memory/local storage and sent as
   a bearer token.

## Out of scope (explicitly deferred)

- PDF bank-statement import.
- SSO and 2FA.

## Acceptance criteria

- `POST /auth/register` creates a user; duplicate email is rejected with 409.
- `POST /auth/login` returns a JWT; wrong credentials return 401.
- `POST /transactions` with a valid JWT creates a transaction (201);
  without a valid JWT returns 401.
- `GET /transactions` returns only the caller's transactions, newest first.
- Angular: login page authenticates and redirects to the transactions page;
  the transactions page lists transactions and can create one.
- `cargo fmt --check`, `cargo clippy -- -D warnings` and `cargo test` pass.

## Suggested ticket breakdown (small, sequential)

1. Domain types (user, transaction, jwt claims) + unit tests.
2. Postgres repository layer (migrations, user + transaction tables).
3. JWT auth gateway (register/login endpoints, hashing, token signing).
4. `POST /transactions` endpoint + validation.
5. `GET /transactions` endpoint (scoped to caller, newest first).
6. Angular login page.
7. Angular transactions page (list + create).
