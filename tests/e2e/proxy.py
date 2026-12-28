"""Proxy TCP de panne : proxy.py <port_ecoute> <port_cible> <fichier_mode>.
up = transparent ; down = connexion coupee ; noack = requete transmise, reponse perdue."""
import asyncio, sys
from pathlib import Path

listen, target, mode_file = int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])

def mode():
    return mode_file.read_text().strip() if mode_file.exists() else "up"

async def pipe(r, w, drop):
    try:
        while data := await r.read(65536):
            if mode() == "down":
                break
            if drop and mode() == "noack":
                break          # le serveur a traite la requete, le client ne le saura pas
            w.write(data)
            await w.drain()
    except OSError:
        pass
    finally:
        w.close()

async def handle(cr, cw):
    if mode() == "down":
        cw.close()
        return
    sr, sw = await asyncio.open_connection("127.0.0.1", target)
    await asyncio.gather(pipe(cr, sw, False), pipe(sr, cw, True))

async def main():
    async with await asyncio.start_server(handle, "127.0.0.1", listen) as s:
        await s.serve_forever()

asyncio.run(main())
