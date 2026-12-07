import html
import json
import os
from datetime import datetime
from pathlib import Path

import anthropic
import feedparser
import markdown
import resend
from dotenv import load_dotenv


def build_email_html(summary_text: str, items: list[dict]) -> str:
    summary_html = markdown.markdown(
        summary_text.strip(),
        extensions=["nl2br"],
    )
    links_html = "".join(
        f'<li><strong>[{html.escape(it["category"])}]</strong> '
        f'{html.escape(it["source"])}: '
        f'<a href="{html.escape(it["link"])}">{html.escape(it["title"])}</a></li>'
        for it in items
    )

    return f"""
    <div style="font-family: Arial, sans-serif; max-width: 640px; margin: 0 auto; color: #1f2937; line-height: 1.6;">
      <h2 style="color: #111827; border-bottom: 2px solid #e5e7eb; padding-bottom: 8px;">
        Radar IA Dev — Resumen del día
      </h2>
      <div style="background: #f9fafb; padding: 16px; border-radius: 8px; margin-bottom: 20px;">
        {summary_html}
      </div>
      <h3 style="color: #111827; font-size: 16px;">Fuentes incluidas hoy</h3>
      <ul style="padding-left: 20px;">
        {links_html}
      </ul>
    </div>
    """


def load_seen_links(data_dir: Path) -> set[str]:
    seen_file = data_dir / "seen_links.json"
    if not seen_file.exists():
        return set()
    try:
        return set(json.loads(seen_file.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, TypeError):
        return set()


def save_seen_links(data_dir: Path, seen_links: set[str]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    seen_file = data_dir / "seen_links.json"
    trimmed = sorted(seen_links)[-1000:]
    seen_file.write_text(json.dumps(trimmed, ensure_ascii=False, indent=2), encoding="utf-8")


def update_archive_json(data_dir: Path, date_iso: str, items_count: int) -> None:
    archive_file = data_dir / "archive.json"
    entries: list[dict] = []

    if archive_file.exists():
        try:
            loaded = json.loads(archive_file.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                entries = [
                    e for e in loaded if isinstance(e, dict) and e.get("date") != date_iso
                ]
        except (json.JSONDecodeError, TypeError):
            entries = []

    entries.append({"date": date_iso, "items_count": items_count})
    entries.sort(key=lambda e: e["date"], reverse=True)
    archive_file.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")


def save_edition_json(
    data_dir: Path,
    date_iso: str,
    summary_md: str,
    summary_html: str,
    items: list[dict],
) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "date": date_iso,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "summary_markdown": summary_md.strip(),
        "summary_html": summary_html,
        "items_count": len(items),
        "items": items,
    }

    daily_file = data_dir / f"{date_iso}.json"
    latest_file = data_dir / "latest.json"

    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    daily_file.write_text(serialized, encoding="utf-8")
    latest_file.write_text(serialized, encoding="utf-8")
    update_archive_json(data_dir, date_iso, len(items))

    return daily_file


def main() -> None:
    project_root = Path(__file__).resolve().parents[2]
    engine_dir = Path(__file__).resolve().parents[1]
    data_dir = project_root / "data"

    load_dotenv(project_root / ".env")

    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    newsletter_from = os.getenv("NEWSLETTER_FROM", "onboarding@resend.dev").strip()
    newsletter_to = os.getenv("NEWSLETTER_TO", "").strip()

    if not anthropic_key:
        raise RuntimeError("Falta ANTHROPIC_API_KEY en el archivo .env")
    if not resend_key or resend_key == "tu_clave_de_resend_aqui":
        raise RuntimeError("Falta poner tu clave real en RESEND_API_KEY en el archivo .env")
    if not newsletter_to:
        raise RuntimeError("Falta NEWSLETTER_TO en el archivo .env")

    config_path = engine_dir / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    max_items = int(config.get("max_items_per_feed", 5))
    feeds = config.get("feeds", [])

    seen_links = load_seen_links(data_dir)

    items = []
    for feed in feeds:
        name = feed.get("name", "Feed")
        url = feed.get("url", "")
        category = feed.get("category", "General")
        parsed = feedparser.parse(url)
        for entry in parsed.entries[:max_items]:
            link = entry.get("link", "").strip()
            if not link or link in seen_links:
                continue
            items.append(
                {
                    "source": name,
                    "category": category,
                    "title": entry.get("title", "Sin título"),
                    "link": link,
                }
            )

    if not items:
        print("No hay noticias nuevas desde la última ejecución.")
        return

    noticias_texto = "\n".join(
        f"- [{it['category']}] ({it['source']}) {it['title']} -> {it['link']}"
        for it in items
    )

    client = anthropic.Anthropic(api_key=anthropic_key)
    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1000,
        messages=[
            {
                "role": "user",
                "content": (
                    "Actúa como un editor técnico para desarrolladores de software e IA. "
                    "Analiza esta lista de enlaces RSS, descarta ruido promocional o irrelevante "
                    "y resume en español las novedades con mayor impacto práctico o técnico.\n\n"
                    "Organiza la respuesta con encabezados claros (`## IA` y `## Dev / Ingeniería`) "
                    "y, en cada punto, indica brevemente: qué es, por qué importa a un dev y una etiqueta "
                    "corta de impacto (`[Alto impacto]` o `[Útil]`). Sé conciso y directo.\n\n"
                    f"{noticias_texto}"
                ),
            }
        ],
    )

    resumen = message.content[0].text
    print("\n--- RESUMEN GENERADO ---\n")
    print(resumen)

    now = datetime.now()
    date_iso = now.strftime("%Y-%m-%d")
    fecha_hoy = now.strftime("%d/%m/%Y")

    summary_html = markdown.markdown(resumen.strip(), extensions=["nl2br"])
    saved_path = save_edition_json(data_dir, date_iso, resumen, summary_html, items)
    print(f"\nEdición guardada en: {saved_path}")

    resend.api_key = resend_key
    html_body = build_email_html(resumen, items)

    email_response = resend.Emails.send(
        {
            "from": newsletter_from,
            "to": [newsletter_to],
            "subject": f"Radar IA Dev | Novedades del {fecha_hoy}",
            "html": html_body,
        }
    )

    seen_links.update(it["link"] for it in items)
    save_seen_links(data_dir, seen_links)

    print(f"\nCorreo enviado correctamente a {newsletter_to}. ID: {email_response}")


if __name__ == "__main__":
    main()