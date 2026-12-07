"""Построение графиков активности (matplotlib -> PNG в BytesIO)."""

from io import BytesIO
from datetime import date, timedelta

import matplotlib
matplotlib.use('Agg')  # безопасный бэкенд для работы из потоков
import matplotlib.pyplot as plt


def create_chart(db_ref, days_count=7):
    data = db_ref.get_range(days_count)
    if not data:
        return None

    dates = []
    minutes = []

    today = date.today()
    for i in range(days_count - 1, -1, -1):
        d = today - timedelta(days=i)
        date_str = d.isoformat()
        dates.append(d)
        minutes.append(data.get(date_str, 0) / 60)

    use_hours = any(m > 180 for m in minutes)

    if use_hours:
        values = [m / 60 for m in minutes]
        ylabel = 'Время (часы)'
        val_format = '{:.1f}'
    else:
        values = minutes
        ylabel = 'Время (минуты)'
        val_format = '{:.0f}'

    fig, ax = plt.subplots(figsize=(12, 6))
    colors = ['#2ecc71' if v > 0 else '#95a5a6' for v in values]

    bars = ax.bar(range(len(dates)), values, color=colors, alpha=0.8, edgecolor='black')

    ax.set_xlabel('Дата', fontsize=12, fontweight='bold')
    ax.set_ylabel(ylabel, fontsize=12, fontweight='bold')
    ax.set_title(f'Активность за последние {days_count} дней', fontsize=14, fontweight='bold', pad=20)

    date_labels = [d.strftime('%d.%m') for d in dates]
    ax.set_xticks(range(len(dates)))

    if days_count > 15:
        visible_labels = [label if idx % 2 == 0 else '' for idx, label in enumerate(date_labels)]
        ax.set_xticklabels(visible_labels, rotation=45, ha='right', fontsize=9)
    else:
        ax.set_xticklabels(date_labels, rotation=45, ha='right')

    for bar, val in zip(bars, values):
        if val > 0:
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + (max(values) * 0.01),
                    val_format.format(val), ha='center', va='bottom', fontsize=8 if days_count > 15 else 9)

    ax.grid(axis='y', alpha=0.3, linestyle='--')
    ax.set_axisbelow(True)
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)

    max_val = max(values) if values else 10
    ax.set_ylim(0, max_val * 1.15 if max_val > 0 else 10)

    buf = BytesIO()
    plt.tight_layout()
    plt.savefig(buf, format='png', dpi=150, bbox_inches='tight')
    buf.seek(0)
    plt.close(fig)

    return buf
