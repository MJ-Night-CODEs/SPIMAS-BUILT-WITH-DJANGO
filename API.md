# SPIMAS REST API

Interactive documentation: `/api/docs/` (OpenAPI files: `/api/schema/` for version 1, `/api/schema/v2/` for version 2).

## Sign in

| | Citizens | Staff |
|---|---|---|
| `username` | phone number | institutional email |
| `password` | yes | yes |
| `otp` | not used | 6-digit authenticator code, unless `STAFF_MFA_REQUIRED=False` in demo mode |

```bash
curl -X POST http://127.0.0.1:8000/api/v1/token/ -H "Content-Type: application/json" \
  -d '{"username": "0780000101", "password": "Spimas-Demo-2026"}'
# 200 {"access": "eyJ...", "refresh": "eyJ..."}

curl http://127.0.0.1:8000/api/v1/me/ -H "Authorization: Bearer <access>"

curl -X POST http://127.0.0.1:8000/api/v1/token/refresh/ -H "Content-Type: application/json" -d '{"refresh": "<refresh>"}'
# 200 {"access": "eyJ..."}
```

This account comes from `python manage.py demo_data add`. The access token lasts 30 minutes and the refresh token 1 day (staff: 8 hours). Deactivating an account, suspending it or changing its password ends its tokens at once, and so does "End sessions".

The API keeps the rules of the website's sign-in pages: phone verification, the shared lockout after 5 wrong passwords (staff 30 minutes, citizens 15 minutes, per account and address), single-use authenticator codes, and no access with a temporary password. Recovery codes and authenticator setup work on the website only. Company and NGO accounts cannot sign in yet, as on the website.

## Staff changes need a confirmation

A staff access token can read. To change something, staff confirm that one request with a new authenticator code. Without it the answer is 403 with `"code": "step_up_required"`. This covers every POST, PUT, PATCH and DELETE of both versions, except `step-up/` itself and `profiles/`. Citizens do not need it.

```bash
# 1. Describe the exact request that follows.
curl -X POST http://127.0.0.1:8000/api/v1/step-up/ -H "Authorization: Bearer <access>" -H "Content-Type: application/json" \
  -d '{"otp": "123456", "method": "POST", "path": "/api/v1/reports/12/decision/", "data": {"action": "review"}}'
# 200 {"step_up": "k3J...", "expires_in": 120}

# 2. Send it, with the same data.
curl -X POST http://127.0.0.1:8000/api/v1/reports/12/decision/ -H "Authorization: Bearer <access>" -H "X-Step-Up: k3J..." \
  -H "Content-Type: application/json" -d '{"action": "review"}'
```

The confirmation works once, for two minutes, for this person and for this method, address and data. Trying it on anything else uses it up. For a file, put `sha256:<hex digest>` in `data`. An authenticator code works once, so a person can confirm about one change every 30 seconds. The audit log records each confirmation, its use and every refusal. Only demo mode with `STAFF_MFA_REQUIRED=False` skips this.

## Endpoints

All addresses start with `/api/v1/` or `/api/v2/`.

| Address | Methods | Who |
|---|---|---|
| `token/`, `token/refresh/` | POST | Anyone with valid credentials |
| `me/` | GET | Signed in: own account with the profile inside |
| `profiles/`, `profiles/{id}/` | GET POST PUT PATCH DELETE | Own profile; administrators all |
| `users/`, `users/{id}/` | GET | Administrators |
| `reports/` | GET | Citizens: own. Engineers: own district. PAC, minister, administrator: all |
| `reports/` | POST | Citizens |
| `reports/{id}/` | GET PUT PATCH DELETE | Read as above. PUT and PATCH edit, DELETE withdraws: the reporter, until the review starts |
| `reports/{id}/tags/` | GET POST PUT DELETE | Read as above; POST adds, PUT replaces, DELETE clears (same rule as editing) |
| `reports/{id}/tags/{tag_id}/` | DELETE | Removes one tag (same rule) |
| `reports/{id}/history/` | GET | Whoever may read the report |
| `reports/{id}/decision/` | POST | Engineer of the district, minister, administrator |
| `tags/`, `categories/` | GET / POST PUT PATCH DELETE | Anyone / administrators |
| `districts/`, `sectors/` | GET | Anyone |
| `companies/` | GET | Engineer, minister, administrator |
| `workorders/`, `workorders/{id}/` | GET / PUT PATCH | Staff / administrators |

PAC members never change anything. A record you may not see answers 404, so its existence stays private.

**Lists** have 10 records per page: `?page=2`, `?page_size=50` (at most 100), `?search=`, `?ordering=-created_at`. Reports also accept `status`, `severity`, `category`, `district` and `tag`; sectors accept `district`; users accept `role`; work orders accept `status` and `report`.

**Limits per minute:** 60 without a token, 300 with one, 10 sign-in attempts. Then 429. Counters use Django's cache, which is separate in each server process by default; configure a shared cache such as Redis when you run several.

## Examples

```http
POST /api/v1/reports/
{"category": 1, "district": 1, "severity": "critical", "description": "Water covers the road", "tags": ["Flooding"]}

201 {"id": 49, "submitted_by": "Aline Uwase", "category": 1, "category_name": "Road", "tags": ["Flooding"], "status": "submitted", ...}
400 {"severity": ["\"huge\" is not a valid choice."], "tags": ["Object with name=nope does not exist."]}
```

```http
POST /api/v1/reports/49/decision/      (engineer)
{"action": "review"}                   then {"action": "assign", "company": 3}
```

Send a photo as `multipart/form-data` in the field `photo` (up to 5 MB).

## Editing and withdrawing reports

The website, v1 and v2 share one policy (`reports/services.py`):

| Status | Reporter | Everyone else |
|---|---|---|
| `submitted` | may edit and withdraw | 403, or 404 when they may not see the report |
| `under_review` and later, `rejected`, `withdrawn` | 403 | 403 or 404 |

- `DELETE reports/{id}/` answers 204 and sets the status to `withdrawn`. **Nothing is deleted:** the report, its photo and its history stay, and the report can still be read. Withdrawing cannot be undone.
- Staff cannot review, assign or resolve a withdrawn report, and it does not count as pending or open.
- The audit log stores the person, time, action, IP address and the old and new value of each changed field (`report_edited`, `report_withdrawn`).
- `Report.delete()` raises an error. The one exception is `manage.py demo_data remove`, which removes only invented rows marked `is_demo`.

```http
DELETE /api/v1/reports/49/   ->  204
GET    /api/v1/reports/49/   ->  200 {"id": 49, "status": "withdrawn", ...}
DELETE /api/v1/reports/49/   ->  403 {"detail": "This report was withdrawn, so it can no longer be changed."}
```

## Versions

| | v1 | v2 |
|---|---|---|
| `submitted_by` (reports), `user` (profiles) | `"Aline Uwase"` | `{"id": 20, "full_name": "Aline Uwase"}` |

Everything else, including security, is the same. Version 1 must not change; put breaking changes in a new version. Any other version answers 404.

## Relationships

| Type | Models | Where |
|---|---|---|
| One-to-one | `User` and `Profile` (also `User` and `Company`) | `accounts/models.py` |
| One-to-many | `User` to `Report`; `Report` to `ReportHistory`; `District` to `Sector`; `WorkOrder` to `Evidence` | `reports/`, `geography/`, `workorders/` |
| Many-to-many | `Report` and `Tag` | `reports/models.py` |

## Try it

**Swagger:** open `/api/docs/`, run `POST token/`, copy `access`, press **Authorize**, paste it under `jwtAuth`.

**Postman:** Import, then paste `http://127.0.0.1:8000/api/schema/`. Set the collection's authorization to Bearer Token with `{{access}}`. In the token request, add this under Scripts, Post-response: `pm.collectionVariables.set("access", pm.response.json().access)`.

**Tests:** `python manage.py test api`

## Design decisions

- **Lecture names.** The lecture's Post, author and username are Report, `submitted_by` and `full_name` here, because SPIMAS users have no username.
- **Reports are not public.** The lecture lets anyone read posts. Reports carry locations and photos and the website never shows them publicly, so the API does not either. Public data: tags, categories, districts and sectors.
- **Reporters stay anonymous.** Only the reporter and administrators see the name; others see "Community member", as on the website.
- **Administrators** are checked by role and superuser status, as in `/admin-panel/`, instead of DRF's `IsAdminUser`, which only looks at `is_staff`.
- **No CORS.** The website and the API share one address, and mobile apps do not need CORS. If another website must call the API, add `django-cors-headers` with that exact address.
- **The website uses its session cookie** and CSRF token for API calls, so no JWT is stored in the browser.
- **Step-up is stricter than the website.** A website session may decide for 15 minutes after a code. A token has no such window, because it can be copied; each change needs its own code.
- **Staff refresh tokens** last 8 hours, like the longest staff website session; then a new authenticator code is needed. Website sessions also end after 15 idle minutes; tokens do not, so apps for staff must store them safely: a stolen token can read, but not change anything. "End sessions", deactivating the account or changing the password ends the tokens at once.
