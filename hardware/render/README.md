# Product renders (SITE_V3)

The website's pictures of the box are rendered from the real case model, so they change when the case does.

```
cd hardware && python3 -m http.server 8765 --bind 127.0.0.1 &
node render/grab.js hero pair        # needs playwright; writes hero.png and pair.png (transparent)
```

`hero` is the box alone, `pair` the box beside a plain indoor camera (a generic shape, no brand).
