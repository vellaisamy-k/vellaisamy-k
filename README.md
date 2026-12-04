<!-- The board, the two Azure scenes and the stats cards are drawn by .github/workflows/profile-cards.yml. Change them in cards.toml. -->

<p align="center">
  <img src="cards/banner.svg" width="100%" alt="Departures board. Vellaisamy K, senior software engineer. Backend: .NET 8, C#, ASP.NET Core. Cloud: Azure, Functions, Bicep. Data: PostgreSQL, SQL Server. Now exploring: Semantic Kernel and Ollama.">
</p>

I design, build and deliver scalable applications with .NET and Azure, from requirements through deployment: microservices, REST APIs and cloud-native systems across healthcare, automotive, payroll and fintech. Lately I'm setting up infrastructure with Bicep and exploring AI with Semantic Kernel and local models.

Read more on [my portfolio and blog](https://vellaisamy-k.github.io) or connect on [LinkedIn](https://www.linkedin.com/in/vellaisamy-k-6a8a50208).

## How I build on Azure

A pattern I keep coming back to: answer the user quickly, and hand slow work to a queue. [Mango](https://github.com/vellaisamy-k/Mango) is a small .NET 8 microservices example of the same idea, with services talking over Azure Service Bus.

<p align="center">
  <img src="cards/flow.svg" width="100%" alt="A request travels from the client through Azure Front Door to a .NET API on App Service, which reads and writes PostgreSQL and answers straight away. Slow work goes onto a Service Bus queue, and an Azure Function picks it up and saves the result in the background.">
</p>

The environment is code too, so it can be built again the same way every time:

<p align="center">
  <img src="cards/deploy.svg" width="100%" alt="A Bicep template declares an App Service plan, the .NET API, a Service Bus namespace, a Function App and a PostgreSQL flexible server. One az deployment group create command builds them, and each resource reports Succeeded.">
</p>

## Projects

Newest first. Each one is described in more detail on [my portfolio](https://vellaisamy-k.github.io/#projects).

| Project | My part | Stack |
|---|---|---|
| **URHealth**<br>Infrastructure as code (current) | Setting up the infrastructure with Bicep. Next: the .NET backend architecture and infrastructure for a 2D game module. | Bicep |
| **Odoo CRM**<br>CRM application built on Odoo | Owned the architecture and infrastructure setup. | Odoo |
| **Planet Smart Gate**<br>Full backend build | Gathered the requirements, built the whole .NET backend, set up the infrastructure and handled deployment. | .NET |
| **Falcon**<br>AI prototype and insights platform | Backend services and orchestration for prototype generation and experiments; REST APIs for experiment tracking and insights; PostgreSQL for structured data and Cosmos DB for unstructured data. | .NET 8, PostgreSQL, Cosmos DB, App Service, Functions, Logic Apps, Service Bus |
| **Planet MOD**<br>VAT refund system for American military personnel in the UAE | Backend APIs, PostgreSQL schema and query tuning, validation rules and secure transaction workflows. | .NET 8, PostgreSQL, App Service, Functions, Service Bus, Notification Hubs |
| **Honeywell LogBook**<br>WCF to .NET Core migration | Led the move of legacy WCF APIs to .NET 6, with xUnit and FakeItEasy tests and SonarQube checks. | .NET 6, SQL Server, xUnit, SonarQube |
| **Edenred C3Portal**<br>Payroll management system | REST APIs on microservices that deploy independently. | .NET Core 3.1, Entity Framework, LINQ |
| **Kare**<br>Healthcare access control | Role-based access control APIs for users and permissions, on a modular ABP Framework design. | ABP Framework, PostgreSQL |
| **Omnex Obot**<br>Compliance rules for automotive documentation | A rule validation engine aligned with ASPICE that cut manual review, plus the stored-procedure business logic behind it. | .NET Framework 4.6 MVC, SQL Server |

## Toolkit

| Area | Tools |
|---|---|
| Languages | C#, JavaScript, TypeScript |
| Backend | .NET 8, ASP.NET Core MVC and Web API, microservices, Entity Framework, Dapper, LINQ |
| Frontend | HTML, CSS, JavaScript, jQuery |
| Data | SQL Server, PostgreSQL, Cosmos DB, MySQL |
| Cloud and DevOps | Azure App Service, Azure Functions, Service Bus, Azure DevOps CI/CD, Bicep |
| Architecture and quality | Clean Architecture, design patterns, REST APIs, Git, SonarQube, xUnit |
| AI | Semantic Kernel with Ollama, ChatGPT, Claude, GitHub Copilot |

## Writing

[**Azure Front Door, explained**](https://vellaisamy-k.github.io/blog/azure-front-door.html): why your web apps need a front door, what it fixes, and how to set one up in the Azure portal, with the Azure CLI and with Bicep.

## Right now

- Setting up URHealth's infrastructure as code with Bicep.
- Next: the .NET backend architecture and infrastructure for a 2D game module.
- On the side: an LLM chat app built with [Semantic Kernel and a local Ollama server](https://github.com/vellaisamy-k/Semantic-Kernal-using-Ollama).

## On GitHub

<p align="center">
  <img src="cards/skyline.svg" width="100%" alt="My contributions over the past year as a 3D city skyline: each day is a building, taller and brighter on busier days">
</p>

<p align="center">
  <img src="cards/overview.svg" alt="GitHub stats: stars, commits, pull requests and lines of code" width="49%">
  <img src="cards/languages.svg" alt="Most used languages by lines of code" width="49%">
</p>
<p align="center">
  <img src="cards/repositories.svg" alt="Top repositories by lines of code" width="49%">
  <img src="cards/activity.svg" alt="Lines of code per month" width="49%">
</p>

## Get in touch

Email me at [vellaisamy3597@gmail.com](mailto:vellaisamy3597@gmail.com), or find me on [LinkedIn](https://www.linkedin.com/in/vellaisamy-k-6a8a50208) and [my portfolio](https://vellaisamy-k.github.io).
