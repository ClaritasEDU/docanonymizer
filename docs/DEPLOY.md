# Running it on your own server

For an NVIDIA DGX Spark, or any Linux machine with an arm64 or amd64 processor. Staff open it in a browser on the office network or VPN. Do not put it on the public internet.

**Before real files go in**, the owner approves the go-live. That approval is not part of this repository. Read "The short version" and "Test evidence" in [IMPLEMENTATION-STATUS.md](../IMPLEMENTATION-STATUS.md) first.

## What runs

| Container | Job | Can reach |
|---|---|---|
| proxy | HTTPS, the only open port | the service |
| service | sign-in, cases, checks, approvals | parser and model |
| parser | opens the files people upload | nothing |
| model | the local AI model | nothing |

There is one service container. Do not scale it. Sessions, locks and running jobs live in its memory.

Give it at least 4 CPU cores and 16 GB of memory, plus room for the model. The defaults allow the parser 10 GB, the service 4 GB and the model 48 GB. Change them in `.env`.

## 1. Build the image

On the Spark this builds arm64. On an Intel or AMD server it builds amd64.

```bash
cd ~/doc-anonymizer && docker build -t docanon:2.0.0 .
```

Prove that it works, locked down and with no network, on made-up files.

```bash
cd ~/doc-anonymizer && docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:size=2g,mode=1777 -v "$PWD/deploy:/t/deploy:ro" -v "$PWD/benchmarks:/t/benchmarks:ro" -w /t docanon:2.0.0 python -m deploy.tests.image
```

## 2. Make the secrets

They live outside this folder. The vault key opens every case. **Keep a copy of `vault.key` somewhere safe and separate from the backups.** Without it nothing can be opened, by anyone.

```bash
sudo install -d -m 0755 /etc/docanon && sudo install -d -m 0700 -o 10001 -g 10001 /etc/docanon/secrets && sudo install -d -m 0700 /etc/docanon/tls
```

```bash
docker run --rm docanon:2.0.0 sh -c 'docanon new-key /tmp/k >&2; cat /tmp/k' | sudo tee /etc/docanon/secrets/vault.key >/dev/null
```

```bash
openssl rand -base64 48 | sudo tee /etc/docanon/secrets/parser.secret >/dev/null
```

Put `server.crt` and `server.key` from your own certificate authority in `/etc/docanon/tls`. Then close the files. The app reads its secrets as user 10001, and the proxy reads the certificate as root.

```bash
sudo sh -c 'chown 10001:10001 /etc/docanon/secrets/* && chown root:root /etc/docanon/tls/* && chmod 0400 /etc/docanon/secrets/* /etc/docanon/tls/*'
```

## 3. Settings

```bash
cd ~/doc-anonymizer/deploy/compose && cp .env.example .env
```

Open `.env` and set the host name staff will type, this server's LAN or VPN address, the two folders, and the model name. Point the host name at the server in your internal DNS.

## 4. Load a model

The model container cannot download anything, so load the model once with a separate container that never sees a document.

```bash
docker volume create docanon_models
```

```bash
docker run -d --name docanon-load -v docanon_models:/models -e OLLAMA_MODELS=/models ollama/ollama
```

```bash
docker exec docanon-load ollama pull llama3.1:8b
```

```bash
docker exec docanon-load chown -R 10001:10001 /models
```

```bash
docker rm -f docanon-load
```

Set `DOCANON_MODEL_NAME=llama3.1:8b` in `.env`. Already have a model server such as vLLM? Start with `--scale model=0` and set `DOCANON_MODEL_URL`. If that address is another machine it must use https.

## 5. Start

With the Spark's GPU:

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose -f compose.yaml -f compose.gpu.yaml up -d
```

Without a GPU:

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose up -d
```

## 6. Add people

There is no default account. Type the password when the command waits, then press Return and Control-D.

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose exec -T service docanon service-user ann --roles operator --password-stdin
```

| Role | Can |
|---|---|
| operator | everything in their own cases, from adding files to restoring |
| reviewer | in cases shared with them, see originals, answer questions, approve |
| restorer | in cases shared with them, turn codes back into names |
| administrator | list and expire cases, not read them |
| service | another program, with a token |

Everyone sees only their own cases until the owner of a case shares it. One person can do the whole job with `operator`. To have a second pair of eyes, share the case with a reviewer.

## 7. Check it

```bash
cd ~/doc-anonymizer && DOCANON_SMOKE_PASSWORD='the password' python3 deploy/tests/smoke.py --host docs.example.internal --address 192.0.2.10 --ca ~/certs/lan-ca.pem --user ann
```

It cleans, approves and restores three made-up files over HTTPS. The account needs the operator role. The script needs Python with the `requests` package, plus `python-docx`, `openpyxl` and `pillow` to make the files, which the desktop install already has.

## Daily work

1. Start a case, pick the kind of material, and add files.
2. Answer the who-is-who questions, read each page beside its cleaned copy, run the check, and approve.
3. Give the approved file or text to the AI.
4. Paste the answer into the same case and download the result.
5. Delete the case when the work is done. Otherwise it expires by itself.

## Backup

The backup is encrypted with the vault key. Copy it off the server.

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose exec -T service sh -c 'docanon backup /tmp/b.docanon >&2 && cat /tmp/b.docanon && rm /tmp/b.docanon' > ~/docanon-backup.docanon
```

A deleted case is still in older backups. Keep backups no longer than your retention rule allows.

## Restore a backup

Practice this before you need it. It goes only into an empty store.

1. Stop the stack.
2. Move the old data aside. Do not delete it until the restore is proven.
3. Restore, start, and run the check from step 7.

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose down
```

```bash
docker run --rm --user 0 -v docanon_cases:/a:ro -v docanon_cases_old:/b docanon:2.0.0 cp -a /a/. /b/
```

```bash
docker volume rm docanon_cases
```

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose run --rm -T --no-deps service sh -c 'cat > /tmp/b.docanon && docanon restore-backup /tmp/b.docanon' < ~/docanon-backup.docanon
```

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose -f compose.yaml -f compose.gpu.yaml up -d
```

## Change the vault key

Do this if the key may have been seen, or once a year. Take a backup first. Old backups still need the old key, so keep it with them.

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose stop service proxy
```

```bash
sudo sh -c "docker run --rm docanon:2.0.0 sh -c 'docanon new-key /tmp/k >&2; cat /tmp/k' > /etc/docanon/secrets/vault.new && chown 10001:10001 /etc/docanon/secrets/vault.new && chmod 0400 /etc/docanon/secrets/vault.new"
```

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose run --rm -T --no-deps -v /etc/docanon/secrets/vault.new:/run/vault.new:ro service docanon rotate-key /run/vault.new
```

```bash
sudo sh -c 'cd /etc/docanon/secrets && mv vault.key vault.old && mv vault.new vault.key'
```

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose up -d --force-recreate service proxy
```

If the third command is cut off, run it again with the same two keys. It picks up where it stopped.

## Update, go back, remove

**Update.** Back up. Build the new version under a new tag, set `DOCANON_IMAGE` in `.env`, and start again. People are signed out, and a file that was being read shows as interrupted.

**Go back.** Set `DOCANON_IMAGE` to the old tag and start again. If the old version cannot read the data, restore the backup you took before the update.

**Remove.** This deletes every case, account and loaded model for good. Take a backup if there is any doubt.

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose down -v
```

Then delete `/etc/docanon`.

## Outside analysis

Off unless you turn it on. When on, a separate container can send an **approved** file to one outside AI provider. That container has no vault key and no original, and it checks the approval signature itself.

Approved text has no names, but it still tells a story. "The only 10th grader who moved here from Peru" can point to one child. Kinds of material marked local only, such as enrollment, IEP, payroll and HR, are never sent.

Before you turn it on, read the provider's terms on keeping and training on data, and write who reviewed them and when in `terms_reviewed`. The container does not start while that is empty.

1. Copy `deploy/connectors.example.json` and `deploy/outbound.example.json` to `/etc/docanon` and fill them in.
2. Put `outbound.secret` and `provider.key` with the other secrets.
3. Set `DOCANON_CONNECTORS` and `DOCANON_OUTBOUND` in `.env`.
4. Allow only the provider's address in your firewall.

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose -f compose.yaml -f compose.gpu.yaml -f compose.outbound.yaml up -d
```

To turn it off, start again without `compose.outbound.yaml` and remove the container it leaves behind.

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose -f compose.yaml -f compose.gpu.yaml up -d --remove-orphans
```

This path was tested with a stand-in provider, never a real one.

## K3s

For a server that already runs K3s. Copy `deploy/k8s/overlays/example`, then set your host name, image and model.

```bash
sudo k3s kubectl create namespace docanon
```

```bash
sudo k3s kubectl -n docanon create secret generic docanon-vault --from-file=vault.key=/etc/docanon/secrets/vault.key
```

```bash
sudo k3s kubectl -n docanon create secret generic docanon-parser --from-file=parser.secret=/etc/docanon/secrets/parser.secret
```

```bash
sudo k3s kubectl -n docanon create secret tls docanon-tls --cert=/etc/docanon/tls/server.crt --key=/etc/docanon/tls/server.key
```

```bash
cd ~/doc-anonymizer && sudo k3s kubectl apply -k deploy/k8s/overlays/example
```

```bash
sudo k3s kubectl -n docanon exec -i deploy/docanon-service -- docanon service-user ann --roles operator,reviewer --password-stdin
```

`deploy/k8s/model-load` is a one-off job that downloads a model into the volume. It was never run against a real cluster, so watch it the first time.

- Keep the service at one replica.
- The network rules need a cluster that enforces NetworkPolicy. K3s does unless it was started with that turned off.
- Traefik sees every visitor under one address unless its Service uses `externalTrafficPolicy: Local`. Without it, one person's wrong passwords can slow sign-in for others.

## Logs

```bash
cd ~/doc-anonymizer/deploy/compose && docker compose logs --tail 200 service
```

They hold times, random ids, counts and error names. No file names, no text, no values. The model's log is off, because model servers can print what they are asked.
