# Depictio workshop: build and share

This codespace has Python and the Depictio CLI installed, in
`~/depictio-workshop/depictio-env`. Every new terminal (menu **Terminal → New
Terminal**) opens in `~/depictio-workshop` with that environment active:

```bash
depictio --version
```

Then follow the lesson from **Your CLI.yaml**:

1. Download your `CLI.yaml` from the workshop server, as the lesson shows.
2. Drag the file from your computer onto the **Explorer** panel on the left: it lands in
   `/workspaces/depictio`.
3. Move it to the folder the CLI reads:

   ```bash
   mkdir -p ~/.depictio
   mv /workspaces/depictio/CLI.yaml ~/.depictio/CLI.yaml
   depictio config check
   ```

`viralrecon.zip`, the run of episode 2, is already in `~/depictio-workshop`: skip its
download and run `unzip viralrecon.zip` there.

Stop the codespace when you are done (**Codespaces → Stop current codespace**): a free
GitHub account includes a monthly quota of codespace hours.
