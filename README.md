# 💎 Diamond — Open Source Discord Bot

An open-source Discord bot with AI features powered by OpenRouter. **Meant to be self-hosted!**

---

## 📥 1. Get the Code

### Option A: Download ZIP (GitHub)
1. Click the green **`<> Code`** button at the top of this page.
2. Select **Download ZIP** and extract the folder to your computer.

### Option B: Clone via Terminal
Run the following commands in your terminal:
```bash
git clone https://github.com
cd .Diamond
```

---

## ⚙️ 2. Environment Setup (`.env`)

There is **no `.env` file included** in this repository for security reasons. You need to create a new file named `.env` in the main project folder (right next to `bot.py`).

Copy and paste the template below into your `.env` file and replace the placeholders with your actual details:

```env
DISCORD_TOKEN=TOKEN HERE
OPENROUTER_API_KEY=PUT OPENROUTER API [for ai features]
GUILD_ID=DISCORD SERVER ID
```

* **`DISCORD_TOKEN`**: Your bot token from the [Discord Developer Portal](https://discord.com).
* **`OPENROUTER_API_KEY`**: Your API key from [OpenRouter](https://openrouter.ai) (required for AI features).
* **`GUILD_ID`**: The ID of the Discord server where you are hosting the bot.

---

## 🚀 3. Run the Bot Locally

Make sure you have **Python** installed, then open your terminal inside the `.Diamond` folder and run:

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Start the bot:**
   ```bash
   python bot.py
   ```
