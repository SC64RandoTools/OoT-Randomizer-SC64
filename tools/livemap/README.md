# Live map

A web page that shows the map tracker live while you play on a SummerCart64: the SC64 bridge
uploads the same memory PopTracker reads, and the page runs the PopTracker pack's own Lua scripts
in the browser ([wasmoon](https://github.com/ceifa/wasmoon), Lua 5.4 compiled to WebAssembly), so
it shows what PopTracker shows: which checks are reachable, which are done, with the pack's logic.

- `poptracker_shim.lua`: the parts of PopTracker's Lua API the pack uses (items, locations, rule
  resolution, memory watches), following PopTracker's sources.
- `index.html`, `livemap.js`: the page. It polls `data/state.json` every 2 seconds.
- `push.php`: receives the bridge's uploads (needs the key from `config.php`) and writes
  `data/state.json`.
- `build.py`: puts the page together with the pack's files into a folder for the web server.

Only the `ootrando_overworldmap_hamsda_coavins` pack (variant "Map Tracker") is supported.

## Setting it up

1. Build: `python3 tools/livemap/build.py tools/livemap/out` (reads the pack from
   `~/PopTracker/packs` and the bridge's overrides from `~/PopTracker/user-override`). The first
   build writes `config.php` with a new key and prints it.
2. Copy `out/` to the server, for example to `/srv/http/navigator/`. PHP must be able to write to
   `data/` and read `config.php`.
3. Protect the folder with a password (HTTP basic auth): the pack's map pictures belong to its
   authors and are not ours to publish. `push.php` must stay reachable without the password; the
   key protects it. An nginx example:

   ```nginx
   location /navigator/ {
       index index.html;
       auth_basic "OoT Navigator";
       auth_basic_user_file /etc/nginx/navigator.htpasswd;
       location ~ \.php$ {
           include fastcgi.conf;
           fastcgi_pass unix:/run/php-fpm/php-fpm.sock;
       }
   }
   location = /navigator/push.php {
       auth_basic off;
       include fastcgi.conf;
       fastcgi_pass unix:/run/php-fpm/php-fpm.sock;
   }
   ```

4. In the bridge window, tick "Live map", enter the address (`https://example.com/navigator/`) and
   the key. On the command line: `--livemap https://example.com/navigator/ KEY`.

Rebuild and copy again after updating the pack; `config.php` and its key stay as they are.
