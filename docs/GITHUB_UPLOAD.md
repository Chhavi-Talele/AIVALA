# Upload the AIVALA Android and iOS source to GitHub

1. Extract the ZIP and enter its top-level folder. Upload the **contents of that folder**, not the ZIP itself.
2. Check that `README.md`, `AIVALA_V3/`, `docs/screenshots/`, and `.gitignore` are in the same Git repository root.
3. Include the entire `AIVALA_V3/src` frontend, its package and configuration files, and the provided native platform source/reference.
4. Do not upload `node_modules`, `dist`, Gradle/Xcode builds, local `.env` secrets, camera recordings, signing credentials, or personal study/presentation materials.
5. For an **empty new repository**, from the extracted folder run:

```bash
git init
git branch -M main
git add .
git status --short
git commit -m "Add AIVALA mobile frontend source and documentation"
git remote add origin https://github.com/USERNAME/REPOSITORY.git
git push -u origin main
```

Only run this on a **new empty remote you own or have permission to push to**. If the repository already exists, clone it, copy in reviewed changes, and commit on the agreed branch; never overwrite another developer's work or force-push.

6. On GitHub, open `README.md` and confirm each screenshot renders beneath its matching step. GitHub image paths are relative and require `docs/screenshots/` to be present.

**Android status:** existing native Android project can be built with the necessary tools; the APK itself is not part of the repository.
**iOS status:** uploaded reference files are incomplete; generate and verify the full iOS native platform on a Mac before exporting an IPA.
