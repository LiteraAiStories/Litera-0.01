import streamlit as st
import sqlite3
import datetime
import os
import urllib.parse
import random
import time
import re
import base64
import io
import json
import requests
from PIL import Image
from openai import OpenAI

# --- НАСТРОЙКА ---
API_KEY = st.secrets["GROQ_API_KEY"]

client = OpenAI(
    base_url="https://api.groq.com/openai/v1",
    api_key=API_KEY
)

# Без лишних пробелов вокруг =
CLOUDFLARE_ACCOUNT_ID = st.secrets["CLOUDFLARE_ACCOUNT_ID"]
CLOUDFLARE_API_TOKEN = st.secrets["CLOUDFLARE_API_TOKEN"]

st.set_page_config(page_title="Litera Stories", page_icon="✒️", layout="centered")

# --- ЗАГРУЗКА ЛОГОТИПА ---
logo_base64 = ""
if os.path.exists("logo.png"):
    with open("logo.png", "rb") as f:
        logo_base64 = base64.b64encode(f.read()).decode()

# --- УПРАВЛЕНИЕ СОСТОЯНИЕМ ---
if "page" not in st.session_state:
    st.session_state.page = "home"
if "current_story" not in st.session_state:
    st.session_state.current_story = None
if "current_image" not in st.session_state:
    st.session_state.current_image = None
if "current_mood" not in st.session_state:
    st.session_state.current_mood = ""
if "image_error" not in st.session_state:
    st.session_state.image_error = None
if "first_load" not in st.session_state:
    st.session_state.first_load = True

# --- БАЗА ДАННЫХ ---
conn = sqlite3.connect("stories.db", check_same_thread=False)
c = conn.cursor()
c.execute("""CREATE TABLE IF NOT EXISTS users (user_id TEXT PRIMARY KEY, last_date TEXT, count_today INTEGER DEFAULT 0)""")
c.execute("""CREATE TABLE IF NOT EXISTS stories (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, mood TEXT, text TEXT, created_at TEXT)""")
conn.commit()

FREE_LIMIT = 2

def get_user_id():
    if "user_id" not in st.session_state:
        import uuid
        st.session_state.user_id = str(uuid.uuid4())
    return st.session_state.user_id

def check_limit(user_id):
    today = datetime.date.today().isoformat()
    c.execute("SELECT last_date, count_today FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    if not row:
        c.execute("INSERT INTO users (user_id, last_date, count_today) VALUES (?, ?, 0)", (user_id, today))
        conn.commit()
        return True, FREE_LIMIT
    last_date, count = row
    if last_date != today:
        c.execute("UPDATE users SET last_date = ?, count_today = 0 WHERE user_id = ?", (today, user_id))
        conn.commit()
        return True, FREE_LIMIT
    return count < FREE_LIMIT, FREE_LIMIT - count

def increment_count(user_id):
    today = datetime.date.today().isoformat()
    c.execute("UPDATE users SET count_today = count_today + 1, last_date = ? WHERE user_id = ?", (today, user_id))
    conn.commit()

def save_story(user_id, mood, text):
    c.execute("INSERT INTO stories (user_id, mood, text, created_at) VALUES (?, ?, ?, ?)", (user_id, mood, text, datetime.datetime.now().isoformat()))
    conn.commit()

def get_stories(user_id):
    c.execute("SELECT mood, text, created_at FROM stories WHERE user_id = ? ORDER BY id DESC", (user_id,))
    return c.fetchall()

# --- ГЕНЕРАЦИЯ ТЕКСТА ---
SYSTEM_PROMPT = """Ты — мастер коротких эмоциональных рассказов.
Твоя задача — написать историю, которая идеально соответствует настроению читателя.
Правила:
1. Объём: 300-500 слов.
2. Стиль: Атмосферный, чувственный, без пафоса.
3. Структура: Мини-зарисовка со светлым (или горько-сладким) финалом.
4. Язык: Русский, литературный.
Ответ должен содержать ТОЛЬКО текст рассказа. Разделяй текст на абзацы (через пустую строку)."""

def generate_story(mood, history=None):
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if history:
        messages.append({"role": "user", "content": f"Продолжи эту историю:\n\n{history}"})
    else:
        messages.append({"role": "user", "content": f"Настроение/запрос читателя: {mood}"})
    try:
        response = client.chat.completions.create(model="openai/gpt-oss-120b", messages=messages, temperature=0.8, max_tokens=900)
        return response.choices[0].message.content
    except Exception as e:
        return f"Ошибка генерации: {e}"

# --- ГЕНЕРАЦИЯ ПРОМПТА С ЗАЩИТОЙ ---
def get_english_image_prompt(russian_mood):
    try:
        response = client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[
                {"role": "system", "content": "You are an AI art director. Translate the user's mood/story description into a short, visual English prompt for an image generator (Stable Diffusion). Focus on scene, lighting, atmosphere, and style (e.g., 'digital art, atmospheric, cinematic lighting, masterpiece'). Output ONLY the prompt text."},
                {"role": "user", "content": russian_mood}
            ],
            temperature=0.7, max_tokens=100
        )
        prompt = response.choices[0].message.content.strip()
        
        # СТРАХОВКА: Если перевод пустой, берем базовый текст
        if len(prompt) < 2:
            return "atmospheric digital art, beautiful lighting, high quality"
        return prompt
    except:
        return "atmospheric digital art, beautiful lighting, high quality"

# --- ГЕНЕРАЦИЯ ОБЛОЖКИ (CLOUDFLARE) ---
def get_cover_image(english_prompt):
    try:
        # Еще одна страховка на всякий случай
        if not english_prompt or len(english_prompt.strip()) < 2:
            english_prompt = "atmospheric digital art, beautiful lighting"

        url = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"
        headers = {"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}"}
        payload = {"prompt": english_prompt}
        
        response = requests.post(url, headers=headers, json=payload, timeout=40)
        
        if response.status_code == 200:
            result = response.json()
            b64_img = result.get("result", {}).get("image")
            if b64_img:
                return base64.b64decode(b64_img), None
            return None, "Сервер вернул 200 OK, но картинки в ответе нет."
        else:
            return None, f"Cloudflare {response.status_code}: {response.text}"
            
    except Exception as e:
        return None, f"Ошибка подключения: {e}"

def format_story(text):
    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', text) if p.strip()]
    if not paragraphs:
        return f"<p>{text}</p>"
    return "".join([f"<p>{p}</p>" for p in paragraphs])

# --- ЭКРАН ЗАГРУЗКИ ---
if st.session_state.first_load and logo_base64:
    preloader_html = f"""
    <style>
        #preloader {{
            position: fixed; top: 0; left: 0; width: 100vw; height: 100vh;
            background-color: #121212; display: flex; justify-content: center; align-items: center;
            z-index: 999999; animation: hidePreloader 1s ease-in-out 2.5s forwards;
        }}
        .logo-anim {{
            width: 300px; opacity: 0;
            animation: pulseAndFade 2s ease-in-out infinite alternate, fadeIn 1s ease-in forwards;
        }}
        @keyframes fadeIn {{ 0% {{ opacity: 0; transform: translateY(20px); }} 100% {{ opacity: 1; transform: translateY(0); }} }}
        @keyframes pulseAndFade {{ 0% {{ transform: scale(0.98); filter: drop-shadow(0 0 10px rgba(255, 255, 255, 0.1)); }} 100% {{ transform: scale(1.02); filter: drop-shadow(0 0 30px rgba(255, 255, 255, 0.3)); }} }}
        @keyframes hidePreloader {{ 0% {{ opacity: 1; visibility: visible; }} 100% {{ opacity: 0; visibility: hidden; }} }}
    </style>
    <div id="preloader"><img src="data:image/png;base64,{logo_base64}" class="logo-anim"></div>
    """
    st.markdown(preloader_html, unsafe_allow_html=True)
    time.sleep(3)
    st.session_state.first_load = False
    st.rerun()

# --- ДИЗАЙН (CSS) ---
custom_css = """
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600&family=Playfair+Display:ital,wght@0,400;0,600;1,400&display=swap');
    #MainMenu { visibility: visible; }
    footer { visibility: hidden; }
    .stDeployButton { display: none; }
    .stApp { background-color: var(--background-color); font-family: 'Inter', sans-serif; }
    .stApp p, .stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp h5, .stApp h6, .stApp span, .stApp label, .stMarkdown { color: var(--text-color) !important; }
    .block-container { max-width: 800px; padding-top: 3rem; padding-bottom: 5rem; }
    .main-logo-container { display: flex; justify-content: center; align-items: center; margin-bottom: 1rem; margin-top: -1rem; }
    .main-logo { max-width: 350px; width: 100%; filter: drop-shadow(0px 5px 15px rgba(0,0,0,0.1)); }
    h1 { font-family: 'Playfair Display', serif !important; font-weight: 600 !important; text-align: center !important; font-size: 3.5rem !important; margin-bottom: 0.5rem !important; }
    .subtitle { text-align: center; color: var(--text-color) !important; opacity: 0.7; margin-bottom: 3rem; font-size: 1.1rem; font-weight: 300; }
    .stTextInput>div>div>input { border-radius: 12px; border: 1px solid rgba(128, 128, 128, 0.3) !important; padding: 18px 24px; font-size: 18px; background-color: var(--secondary-background-color) !important; color: var(--text-color) !important; box-shadow: 0 4px 15px rgba(0,0,0,0.05); }
    .stTextInput>div>div>input:focus { border-color: var(--primary-color) !important; box-shadow: 0 0 0 3px rgba(99, 102, 241, 0.3) !important; }
    div[data-testid="stButton"] > button { border-radius: 12px !important; background-color: transparent !important; color: var(--text-color) !important; border: 1px solid rgba(128, 128, 128, 0.3) !important; font-weight: 500 !important; font-size: 16px !important; padding: 12px 20px !important; transition: all 0.2s ease !important; box-shadow: none !important; width: 100%; }
    div[data-testid="stButton"] > button:hover { border-color: var(--primary-color) !important; color: var(--primary-color) !important; background-color: rgba(128, 128, 128, 0.05) !important; }
    div[data-testid="stButton"] > button[kind="primary"] { background-color: var(--primary-color) !important; color: #FFFFFF !important; border: none !important; box-shadow: 0 4px 15px rgba(99, 102, 241, 0.4) !important; }
    div[data-testid="stButton"] > button[kind="primary"]:hover { filter: brightness(1.1) !important; transform: translateY(-2px) !important; box-shadow: 0 6px 20px rgba(99, 102, 241, 0.6) !important; }
    .story-card { background: var(--secondary-background-color); padding: 50px 60px; border-radius: 20px; box-shadow: 0 10px 40px rgba(0,0,0,0.1); margin-top: 20px; margin-bottom: 40px; border: 1px solid rgba(128, 128, 128, 0.2); }
    .story-text { font-family: 'Playfair Display', serif; font-size: 21px; line-height: 1.9; color: var(--text-color); }
    .story-text p { text-indent: 40px; margin-bottom: 20px; }
    [data-testid="stSidebar"] { background-color: var(--secondary-background-color); }
    [data-testid="stSidebar"] div[data-testid="stButton"] > button { text-align: left !important; padding: 8px 12px !important; border: 1px solid transparent !important; }
    [data-testid="stSidebar"] div[data-testid="stButton"] > button:hover { background-color: rgba(128, 128, 128, 0.1) !important; border-color: rgba(128, 128, 128, 0.2) !important; }
    .features-grid { display: flex; justify-content: space-between; text-align: center; margin-top: 4rem; margin-bottom: 4rem; opacity: 0.8; }
    .feature-item { flex: 1; padding: 0 10px; }
    .feature-icon { font-size: 2rem; margin-bottom: 10px; }
    .feature-title { font-weight: 600; font-size: 1rem; margin-bottom: 5px; }
    .feature-desc { font-size: 0.85rem; opacity: 0.7; }
    .quote-block { text-align: center; padding: 2rem; border-top: 1px solid rgba(128, 128, 128, 0.2); border-bottom: 1px solid rgba(128, 128, 128, 0.2); margin-bottom: 3rem; }
    .quote-text { font-family: 'Playfair Display', serif; font-size: 1.5rem; font-style: italic; line-height: 1.5; margin-bottom: 10px; }
    .quote-author { font-size: 0.9rem; text-transform: uppercase; letter-spacing: 1px; opacity: 0.6; }
    .footer { text-align: center; font-size: 0.8rem; opacity: 0.5; margin-top: 2rem; }
</style>
"""
st.markdown(custom_css, unsafe_allow_html=True)

# --- САЙДБАР ---
with st.sidebar:
    st.markdown("<h2 style='font-family: Playfair Display; font-size: 1.5rem;'>📚 Библиотека</h2>", unsafe_allow_html=True)
    user_id = get_user_id()
    stories = get_stories(user_id)
    
    if not stories:
        st.info("Пока пусто. Создайте первую историю!")
    else:
        for i, (mood, text, created) in enumerate(stories[:10]):
            if st.button(f"📖 {mood[:25]}...", key=f"story_{i}"):
                st.session_state.current_story = text
                st.session_state.current_mood = mood
                st.session_state.current_image = None
                st.session_state.image_error = None
                st.session_state.page = "story"
                st.rerun()

# --- ЛОГИКА СТРАНИЦ ---
if st.session_state.page == "home":
    if logo_base64:
        st.markdown(f'<div class="main-logo-container"><img src="data:image/png;base64,{logo_base64}" class="main-logo"></div>', unsafe_allow_html=True)
    else:
        st.markdown("<h1>✒️ Litera Stories</h1>", unsafe_allow_html=True)
        
    st.markdown("<p class='subtitle'>Ваш личный автор историй по настроению. Опишите, что вы чувствуете, и мы создадим для вас уникальный рассказ.</p>", unsafe_allow_html=True)

    mood = st.text_input("", placeholder="Опишите ваше настроение или идею...", label_visibility="collapsed")

    st.markdown("<p style='text-align: center; margin-top: 20px; opacity: 0.6; font-size: 14px;'>Или выберите готовую идею:</p>", unsafe_allow_html=True)
    
    col1, col2, col3 = st.columns(3)
    if col1.button("🌧 Грустный вечер"):
        mood = "Грустный дождливый вечер, но с каплей надежды"
    if col2.button("🚀 Космос"):
        mood = "Одинокий космонавт находит нечто необычное на далекой планете"
    if col3.button("☕ Париж"):
        mood = "Уютное утро в маленьком парижском кафе, запах круассанов и кофе"

    st.write("") 
    generate_btn = st.button("✨ Написать историю", type="primary")

    if generate_btn:
        if not mood.strip():
            st.error("Пожалуйста, опишите настроение или выберите идею.")
        else:
            allowed, remaining = check_limit(user_id)
            if not allowed:
                st.warning("🔒 Бесплатный лимит на сегодня исчерпан. Подписка скоро появится!")
            else:
                with st.spinner("Писатель обдумывает сюжет..."):
                    result = generate_story(mood)
                    
                if result.startswith("Ошибка"):
                    st.error(result)
                else:
                    with st.spinner("Художник рисует иллюстрацию..."):
                        english_prompt = get_english_image_prompt(mood)
                        image_bytes, error_msg = get_cover_image(english_prompt)
                    
                    st.session_state.current_story = result
                    st.session_state.current_image = image_bytes
                    st.session_state.image_error = error_msg
                    st.session_state.current_mood = mood
                    save_story(user_id, mood, result)
                    increment_count(user_id)
                    
                    st.session_state.page = "story"
                    st.rerun()
    
    st.markdown("""
    <div class="features-grid">
        <div class="feature-item"><div class="feature-icon">💭</div><div class="feature-title">1. Опишите идею</div><div class="feature-desc">Расскажите о настроении</div></div>
        <div class="feature-item"><div class="feature-icon">✍️</div><div class="feature-title">2. ИИ творит</div><div class="feature-desc">Нейросеть пишет и рисует</div></div>
        <div class="feature-item"><div class="feature-icon">📖</div><div class="feature-title">3. Читайте</div><div class="feature-desc">Погружайтесь в историю</div></div>
    </div>
    <div class="quote-block">
        <div class="quote-text">«Истории — это свет, который мы зажигаем в темноте»</div>
        <div class="quote-author">Litera Stories</div>
    </div>
    <div class="footer">© 2026 Litera Stories. Создано с любовью к литературе.</div>
    """, unsafe_allow_html=True)

elif st.session_state.page == "story":
    if st.button("← Вернуться на главную"):
        st.session_state.page = "home"
        st.rerun()
        
    st.markdown(f"<h1 style='font-size: 2.5rem !important; margin-top: 1rem;'>✨ Ваша история</h1>", unsafe_allow_html=True)
    
    if st.session_state.current_image:
        st.image(st.session_state.current_image, width='stretch')
    elif st.session_state.get("image_error"):
        st.error(f"Ошибка генерации картинки: {st.session_state.image_error}")
    else:
        st.info("🎨 Иллюстрация не загрузилась. Наслаждайтесь текстом истории!")
    
    formatted_text = format_story(st.session_state.current_story)
    st.markdown(f'<div class="story-card"><div class="story-text">{formatted_text}</div></div>', unsafe_allow_html=True)
    
    st.write("")
    if st.button("➡️ Продолжить эту историю", type="primary"):
        allowed, remaining = check_limit(user_id)
        if not allowed:
            st.warning("🔒 Лимит на сегодня исчерпан.")
        else:
            with st.spinner("Продолжаем сюжет..."):
                new_text = generate_story(st.session_state.current_mood, history=st.session_state.current_story)
                if not new_text.startswith("Ошибка"):
                    st.session_state.current_story += "\n\n" + new_text
                    save_story(user_id, "Продолжение: " + st.session_state.current_mood, new_text)
                    increment_count(user_id)
                    st.rerun()