# -*- coding: utf-8 -*-
"""
放課後スクエア - Flask + Azure Table Storage版

セットアップ:
    pip install -r requirements.txt

環境変数 AZURE_STORAGE_CONNECTION_STRING に Azure Storage の
接続文字列を設定してから実行:
    python houkago_square.py

ブラウザ:
    http://127.0.0.1:5000

HTMLはこのPythonファイルと同じフォルダの houkago_square.html を読み込みます。
"""

import json
import os
import secrets
import time
from pathlib import Path

from flask import Flask, jsonify, request, make_response, send_file
from azure.data.tables import TableServiceClient, UpdateMode
from azure.core.exceptions import ResourceNotFoundError, AzureError

BASE_DIR = Path(__file__).resolve().parent
HTML_FILE = BASE_DIR / "houkago_square.html"
TABLE_NAME = os.getenv("AZURE_TABLE_NAME", "AfterSchoolPosts")
CONNECTION_STRING = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
CATEGORIES = ["学校生活", "雑談", "勉強", "趣味", "恋愛", "質問"]

STARTER_POSTS = [
    {"id": 1, "title": "みんなのおすすめの勉強方法は？", "category": "勉強",
     "body": "テスト前って何から始めてる？効率のいい勉強方法があったら教えてほしい！",
     "date": int((time.time() - 3600) * 1000), "likes": 4, "liked_by": [], "comments": []},
    {"id": 2, "title": "放課後どこに寄り道してる？", "category": "学校生活",
     "body": "最近いつも同じ場所になっちゃうので、おすすめスポットを知りたい！",
     "date": int((time.time() - 7200) * 1000), "likes": 8, "liked_by": [], "comments": []},
    {"id": 3, "title": "最近ハマっている曲を教えて！", "category": "趣味",
     "body": "通学中に聴く曲を増やしたい！ジャンル問わずおすすめ募集中🎧",
     "date": int((time.time() - 10800) * 1000), "likes": 6, "liked_by": [], "comments": []},
]


def connect_table():
    if not CONNECTION_STRING:
        raise RuntimeError(
            "環境変数 AZURE_STORAGE_CONNECTION_STRING が未設定です。"
            "Azure Storage の接続文字列を設定してください。"
        )
    service = TableServiceClient.from_connection_string(CONNECTION_STRING)
    service.create_table_if_not_exists(TABLE_NAME)
    return service.get_table_client(TABLE_NAME)


table_client = connect_table()
app = Flask(__name__)


def entity_to_post(entity):
    return {
        "id": int(entity["RowKey"]),
        "title": entity.get("title", ""),
        "category": entity.get("category", ""),
        "body": entity.get("body", ""),
        "date": int(entity.get("created_at", 0)),
        "likes": int(entity.get("likes", 0)),
        "liked_by": json.loads(entity.get("liked_by", "[]")),
        "comments": json.loads(entity.get("comments", "[]")),
    }


def post_to_entity(post):
    return {
        "PartitionKey": "posts",
        "RowKey": str(post["id"]),
        "title": post["title"],
        "category": post["category"],
        "body": post["body"],
        "created_at": str(post["date"]),
        "likes": int(post["likes"]),
        "liked_by": json.dumps(post.get("liked_by", []), ensure_ascii=False),
        "comments": json.dumps(post.get("comments", []), ensure_ascii=False),
    }


def get_post(post_id):
    try:
        entity = table_client.get_entity("posts", str(post_id))
        return entity_to_post(entity)
    except ResourceNotFoundError:
        return None


def save_post(post):
    table_client.upsert_entity(
        entity=post_to_entity(post),
        mode=UpdateMode.REPLACE,
    )


def seed_posts_if_empty():
    existing = list(table_client.query_entities(
        query_filter="PartitionKey eq 'posts'",
        results_per_page=1,
    ))
    if not existing:
        for post in STARTER_POSTS:
            save_post(post)


seed_posts_if_empty()


@app.get("/")
def index():
    if not HTML_FILE.exists():
        return "houkago_square.html が見つかりません。Pythonファイルと同じフォルダに置いてください。", 404
    return send_file(HTML_FILE)


@app.get("/api/posts")
def list_posts():
    client_id = request.cookies.get("square_client")
    is_new_client = not client_id
    if is_new_client:
        client_id = secrets.token_urlsafe(24)

    entities = table_client.query_entities(
        query_filter="PartitionKey eq 'posts'"
    )
    result = []
    for entity in entities:
        post = entity_to_post(entity)
        post["liked"] = client_id in post["liked_by"]
        post.pop("liked_by", None)
        result.append(post)

    result.sort(key=lambda p: p["date"], reverse=True)
    response = make_response(jsonify(result))
    if is_new_client:
        response.set_cookie(
            "square_client", client_id, max_age=60 * 60 * 24 * 365,
            httponly=True, samesite="Lax"
        )
    return response


@app.post("/api/posts")
def create_post():
    values = request.get_json(silent=True) or {}
    title = str(values.get("title", "")).strip()
    category = str(values.get("category", "")).strip()
    body = str(values.get("body", "")).strip()

    if not title or not body:
        return jsonify(error="タイトルと本文を入力してください。"), 400
    if len(title) > 60 or len(body) > 1000:
        return jsonify(error="タイトルまたは本文が長すぎます。"), 400
    if category not in CATEGORIES:
        return jsonify(error="カテゴリが正しくありません。"), 400

    now = int(time.time() * 1000)
    post = {
        "id": now, "title": title, "category": category, "body": body,
        "date": now, "likes": 0, "liked_by": [], "comments": [],
    }
    try:
        save_post(post)
    except AzureError:
        app.logger.exception("投稿保存に失敗しました")
        return jsonify(error="Azureへの投稿保存に失敗しました。接続設定を確認してください。"), 500
    return jsonify(ok=True, id=post["id"]), 201


@app.post("/api/posts/<int:post_id>/like")
def toggle_like(post_id):
    client_id = request.cookies.get("square_client")
    if not client_id:
        return jsonify(error="ページを再読み込みしてから試してください。"), 400
    try:
        post = get_post(post_id)
        if post is None:
            return jsonify(error="投稿が見つかりません。"), 404

        liked_by = post["liked_by"]
        if client_id in liked_by:
            liked_by.remove(client_id)
            post["likes"] = max(0, post["likes"] - 1)
        else:
            liked_by.append(client_id)
            post["likes"] += 1
        save_post(post)
        return jsonify(ok=True, likes=post["likes"])
    except AzureError:
        app.logger.exception("いいね更新に失敗しました")
        return jsonify(error="Azureへの保存に失敗しました。"), 500


@app.post("/api/posts/<int:post_id>/comments")
def add_comment(post_id):
    values = request.get_json(silent=True) or {}
    comment = str(values.get("comment", "")).strip()
    if not comment or len(comment) > 200:
        return jsonify(error="コメントは1〜200文字で入力してください。"), 400
    try:
        post = get_post(post_id)
        if post is None:
            return jsonify(error="投稿が見つかりません。"), 404
        post["comments"].append(comment)
        save_post(post)
        return jsonify(ok=True), 201
    except AzureError:
        app.logger.exception("コメント保存に失敗しました")
        return jsonify(error="Azureへの保存に失敗しました。"), 500


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
