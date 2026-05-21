# Upload EcoSound-Agent to GitHub

## Method 1: Web upload

1. Open GitHub.
2. Click `+` in the top-right corner.
3. Select `New repository`.
4. Repository name: `EcoSound-Agent`.
5. Description: `AI-assisted bird acoustic event filtering and manual review pipeline for forest biodiversity monitoring.`
6. Select `Public` if you want to display it on your profile.
7. Click `Create repository`.
8. Click `Add file` → `Upload files`.
9. Drag all files in this folder into the upload area.
10. Click `Commit changes`.

## Method 2: Git command line

```bash
cd EcoSound-Agent
git init -b main
git add .
git commit -m "Initial commit: EcoSound-Agent pipeline"
git remote add origin https://github.com/YOUR_USERNAME/EcoSound-Agent.git
git push -u origin main
```

## Pin repository to your GitHub profile

1. Open your GitHub profile page.
2. Click `Customize your pins`.
3. Select `EcoSound-Agent`.
4. Save.
