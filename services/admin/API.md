# Admin API

Who works for the company, where, and with what rights. Issues login tokens (design doc §4.1, §5.1, §6.2 S1, §6.3 E1).

Conventions from `docs/implementation-plan.md` §3 apply to every endpoint:

- Through the gateway the prefix is `/api/admin`. The service itself serves `/branches`, with no trailing slash.
- JSON is `snake_case`. Errors are `{"error": {"code": "...", "message": "...", "details": {}}}`.
- Writes are for `HQ_ADMIN`. A new role grant takes effect at the user's next login, when the token is issued.

| Method and path | Phase | Roles |
|---|---|---|
| `GET /health` | 1 (built) | none |
| `POST /auth/login`, `GET /auth/me` | 1 (built) | none, any |
| `GET /branches?status=` | 1 (built) | any staff; HQ sees all, others their own |
| `GET /branches/{branch_id}` | 1 (built) | any staff with a grant on that branch; HQ any |
| `POST /branches`, `PATCH /branches/{branch_id}` | 1 (built) | HQ |
| `POST /branches/{branch_id}/close` | 2 (built) | HQ |
| `GET /users?q=`, `POST /users` | 2 (built) | HQ |
| `GET /users/{user_id}`, `PATCH /users/{user_id}` | 2 (built) | HQ |
| `POST /users/{user_id}/roles` | 2 (built) | HQ |
| `DELETE /users/{user_id}/roles/{grant_id}` | 2 (built) | HQ |

## Login

`POST /auth/login {"email", "password"}` returns a token that lasts 8 hours:

```json
{"access_token": "…", "token_type": "Bearer", "expires_in": 28800,
 "user": {"user_id": "…", "full_name": "…", "email": "…", "roles": [{"role": "BRANCH_MANAGER", "branch_id": "BR-01"}]}}
```

A wrong email or password, or a `DISABLED` user, returns 401 `INVALID_CREDENTIALS`. `GET /auth/me` returns the same `user` object, read from the caller's token.

## Branches

A branch is `{"branch_id": "BR-01", "name", "address", "region", "timezone", "status", "opened_on"}`. `status` is `OPEN` or `CLOSED`. `branch_id` is `BR-` and 2 to 4 digits, is set on create and never changes. `PATCH` takes any of the other fields except `status`.

`GET /branches` returns `{"results": [], "count": n}` with every branch the caller may see, not paginated; `?status=` keeps one status. `GET /branches/{branch_id}` returns one branch. `POST /branches` returns 201, or 409 `BRANCH_EXISTS` when the ID is taken (409 `NO_SHOP` before the bootstrap has created the shop).

`timezone` is always the business time zone, `Asia/Phnom_Penh` (design doc §1 leaves multiple time zones out of scope). Any other value returns 400 `VALIDATION_ERROR`. The field stays in the branch and in `branch.upserted` because the contract names it.

`POST /branches/{branch_id}/close` sets `status` to `CLOSED`, revokes every active role grant on the branch, and returns the branch. Branches are never deleted.

Create, patch and close each publish `branch.upserted` with `branch_id, name, region, timezone, status`, keyed by `branch_id`.

## Users and role grants

A user is `{"user_id", "email", "full_name", "status", "roles", "created_at"}`, where `roles` lists the active grants `{"grant_id", "role_code", "branch_id", "granted_at"}`.

- `GET /users` returns `{"results": [], "count": n}`, not paginated. `?q=` matches part of the email or full name.
- `POST /users {"email", "full_name", "password"}` creates an `ACTIVE` user. Emails are stored lower-case and must be unique. Passwords have at least 8 characters.
- `PATCH /users/{id}` takes any of `full_name`, `status` (`ACTIVE` or `DISABLED`) and `password`. The email never changes. Setting your own account to `DISABLED` returns 409 `CANNOT_DISABLE_SELF`.
- `POST /users/{id}/roles {"role_code": "CASHIER", "branch_id": "BR-01"}` grants a role. `BRANCH_MANAGER` and `CASHIER` need an open branch; `HQ_ADMIN` takes `branch_id: null`. Granting a role the user already holds returns the existing grant with 200 instead of 201, so the seed can re-run.
- `DELETE /users/{id}/roles/{grant_id}` revokes the grant (sets `revoked_at`) and returns 204. Revoking your own `HQ_ADMIN` grant returns 409 `CANNOT_REVOKE_OWN_ADMIN`. Only an HQ admin can do either, so the last HQ admin can never be locked out.
