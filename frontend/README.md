# Интерфейс

React, TypeScript и Vite. Кабинеты студента и администратора, учебные работы, достижения, проверка документов, учебный профиль, конкурсы и редактор требований И/ИЛИ.

## Разработка

Node.js 22.12+; API должен работать на localhost:8080:

```powershell
cd frontend
npm ci
npm run dev
```

Vite проксирует /api на localhost:8080. Если порт 5173 занят контейнером frontend, остановите его перед запуском Vite. Cookie отправляется с запросами; токены в localStorage не хранятся.

Проверка и сборка: `npm run build`. Контейнерная сборка, тестовые аккаунты и ограничения функций — в [корневом README](../README.md).

Основные компоненты: App.tsx, Achievements.tsx, AchievementCard.tsx, AcademicProfile.tsx, Competitions.tsx и CompetitionRules.tsx. API и типы: src/api/driveApi.ts; стили: src/styles.css.
