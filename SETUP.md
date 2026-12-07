# Setting up the Warren scanner (no programming needed)

About 30 minutes, all in your web browser. Everything here is free.
Never paste a key or password into a chat: keys go only into GitHub Secrets (step 7).

## Step 1. Make a free GitHub account
Go to https://github.com/signup and follow the prompts (email, password, username).
Remember your username: it becomes part of your ALERTS.md link.

## Step 2. Create the repository
1. Signed in to GitHub, click the **+** at the top right, then **New repository**.
2. Repository name: `warren-scanner`.
3. Choose **Public** (unlimited free run time, and Warren can read the alerts by link).
   Your keys stay private either way.
4. Leave "Add a README" unticked. Click **Create repository**.

## Step 3. Upload the files
1. Unzip `warren-scanner.zip` on your computer and open the `warren-scanner` folder.
2. On the new repository's page, click the link **uploading an existing file**.
3. Select everything inside the folder (the `data`, `scanner`, `setup` and `tests` folders
   and all the files) and drag it onto the GitHub page. Wait until every file is listed.
4. Click **Commit changes** at the bottom.

## Step 4. Add the schedule file
1. In the repository, click **Add file**, then **Create new file**.
2. In the name box, type exactly: `.github/workflows/scanner.yml`
   (each `/` makes a folder; that's expected).
3. In a second tab, open `setup/scanner.yml` in your repository and click the copy icon
   ("Copy raw file") at the top right of the file. Paste it into the big box in the first tab.
4. Click **Commit changes**, then **Commit changes** again.

## Step 5. Get your free Finnhub key
1. Go to https://finnhub.io and click **Get free API key**. Sign up.
2. Your dashboard shows your API key. Keep the tab open for step 7.

## Step 6. Get your free Massive key
1. Go to https://massive.com and sign up for the free plan.
2. In your dashboard, open **API Keys** and keep the tab open for step 7.

## Step 7. Add the three secrets
In your repository: **Settings** (top menu) > **Secrets and variables** (left) > **Actions** >
**New repository secret**. Add each of these, clicking **Add secret** after each:

| Name | Secret |
|---|---|
| `SEC_USER_AGENT` | your name and email, like `Albert Smith albert@example.com` (the SEC requires this) |
| `FINNHUB_API_KEY` | the key from step 5 |
| `MASSIVE_API_KEY` | the key from step 6 |

## Step 8. Run each job once by hand
1. Click the **Actions** tab, then **Warren scanner** on the left.
2. Click **Run workflow**, pick `tests`, click the green **Run workflow**. Wait for a green tick (1 to 2 minutes).
3. Do the same with `weekly`. This one takes about 10 to 30 minutes. When it's green,
   open `data/quality_list.json` in the repository to see the quality list.
4. Then `nightly`, then `intraday`. Each takes a few minutes.
   A red cross means something failed: click it and read the summary at the bottom.

## Step 9. Make sure the alert emails reach you
1. On the repository page, click **Watch** (top right) and choose **All Activity**.
2. At https://github.com/settings/notifications make sure **Email** is ticked for watching.

## Your links for Warren
- Readable page: `https://github.com/YOUR-USERNAME/warren-scanner/blob/main/ALERTS.md`
- Plain text (best for Warren): `https://raw.githubusercontent.com/YOUR-USERNAME/warren-scanner/main/ALERTS.md`
- Data: `https://raw.githubusercontent.com/YOUR-USERNAME/warren-scanner/main/data/alerts.json`
