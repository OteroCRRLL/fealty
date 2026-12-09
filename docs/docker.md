# Running Fealty with Docker

Docker runs Fealty in a container: a sealed box with Python and everything Fealty needs, the
same on Windows, macOS and Linux. Useful for a home server or NAS, or if you already use Docker.
On a Windows PC, the normal installer (see the README) is simpler.

## Start

You need [Docker](https://docs.docker.com/get-docker/) (on Windows: Docker Desktop, with WSL 2).

1. Download the latest release zip from
   [Releases](https://github.com/OteroCRRLL/fealty/releases) and unzip it. Use the release zip,
   not "Download ZIP" of the repository: only the release includes `shared-client.toml`, which
   gives the one-click **Connect with Google**.
2. In that folder, run:

   ```
   docker compose up -d
   ```

   The first time it builds the image (about a minute).
3. Open <http://127.0.0.1:8000> and follow the Setup page.

## Your data

The database, the logs and `.env` (your login, encrypted, and your keys) live in two Docker
volumes, `fealty-data` and `fealty-logs`, not inside the container. Replacing the container or
the image keeps them. `docker compose down` keeps them too; only `docker compose down -v`
deletes them (and with them, everything Fealty stored).

## Update

Download the new release, unzip it, and in its folder run:

```
docker compose up -d --build
```

The volumes are found by name, so the new version uses your existing data.

## Fealty on another computer (server, NAS)

By default Fealty only answers on the computer where Docker runs (`127.0.0.1:8000:8000` in
`compose.yaml`). To open it from other devices of your home network:

1. In `compose.yaml`, change the port line to `"8000:8000"`.
2. **Required:** add the server's address to `FEALTY_SERVER__LOCAL_ADDRESSES`, for example
   `'["192.168.1.50:8000"]'`. Opened from that address, Fealty treats you as the owner: no PIN,
   Setup page allowed. From then on *only* the addresses listed count, not `127.0.0.1`.
   Why it's required: Fealty recognises "this computer" by the address the browser says it is
   visiting, and any device of your network could claim `127.0.0.1`. Without this step, anyone
   on your network can reach the Setup page.
3. Anyone who can open the listed address is the owner too, so **only use addresses of your home
   network, never one reachable from the internet**, and only on a network you trust.
4. `docker compose up -d`.

**Logging in with Google from another computer.** After you allow access, Google sends your
browser to `http://127.0.0.1:8000/…`, which is the computer you are on, not the server: the page
won't load. That's expected. Copy the whole address from the browser's bar, and on Fealty's Setup
page open **"Fealty runs on another computer?"**, paste it and press **Finish connecting**.
If Fealty is *also* running on the computer you log in from, close it first: otherwise that copy
answers the address and it disappears from the bar before you can copy it.

For the phone (outside your home), see [phone.md](phone.md): it works the same with Docker.

## Don't publish the image

An image built from a release contains `shared-client.toml` (Fealty's shared Google client, the
one-click login). That's fine on your own machines, but don't push the image to a public
registry such as Docker Hub.

## Another port

Google sends the login back to the port Fealty listens on, so both numbers of the port line must
be equal and match `FEALTY_SERVER__PORT`. For port 8100: `"127.0.0.1:8100:8100"` and
`FEALTY_SERVER__PORT: "8100"`.
