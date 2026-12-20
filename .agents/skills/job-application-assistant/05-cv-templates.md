---
framework_version: 1.6.0
---

# CV Templates and Tailoring Guide

**CRITICAL DIRECTIVE**: You are generating a highly tailored 2-page CV for a specific job application. You MUST strictly adhere to the `templates/cv/ats_clean/template.tex` layout (1:1 formatting). DO NOT use `moderncv` or any other template. 

## 1. Output Files & Compilation
- **Output file:** `cv/main_<company>_<role>.tex`
- **Compile command:** `tectonic cv/main_<company>_<role>.tex`

## 2. Master Reference Data
- **CRITICAL:** You MUST read `config/profile.json` (`experience`, `education`, `technical_skills_groups`, `canonical_employers`) to source the user's raw experience, projects, education, and technical skills. 
- Do not make up experience. Do not pull from hallucinated memories. Only pull from that profile file.

## 3. The Strict Preamble & Header Boilerplate
You MUST start every generated CV with EXACTLY this code. Do not change margins, fonts, spacing, or colors.

```latex
\documentclass[a4paper,10pt]{article}
\usepackage[T1]{fontenc}
\usepackage[utf8]{inputenc}
\usepackage[english]{babel}
\usepackage{lmodern}
\usepackage[top=1.6cm,bottom=1.8cm,left=1.9cm,right=1.9cm]{geometry}
\usepackage{titlesec,enumitem,xcolor,graphicx,lastpage,fancyhdr}
\usepackage{fontawesome5}
\usepackage[hidelinks]{hyperref}

\hypersetup{colorlinks=true,urlcolor=blue!70!black,linkcolor=blue!70!black}
\pagestyle{fancy}\fancyhf{}\renewcommand{\headrulewidth}{0pt}
\fancyfoot[C]{\small\color{gray}Page \thepage\ of \pageref{LastPage}}
\setlength{\parindent}{0pt}

\titleformat{\section}{\large\bfseries\color{blue!70!black}}{}{0em}{}[\vspace{-0.7em}\rule{\textwidth}{0.5pt}]
\titlespacing{\section}{0pt}{9pt}{5pt}
\setlist[itemize]{leftmargin=1.1em,itemsep=2pt,topsep=2pt,parsep=0pt}
\newcommand{\role}[4]{\vspace{3pt}\noindent\hspace{0.6em}\parbox[t]{0.38\textwidth}{\raggedright\textbf{#1}}\hfill\parbox[t]{0.58\textwidth}{\raggedleft\textit{#2}}\\{\textit{#3}\hfill\textit{#4}}\vspace{1pt}}

\begin{document}
\noindent
\begin{minipage}[t]{0.78\textwidth}
\vspace{0pt}
{\huge\bfseries <CANDIDATE_NAME>}\\[8pt]
{\small \faPhone\ <PHONE> \quad \faEnvelope\ \href{mailto:<EMAIL>}{<EMAIL>} \quad \faLinkedin\ \href{<LINKEDIN_URL>}{Linkedin} \quad \faMapMarker*\ <LOCATION>}
\end{minipage}\hfill
\begin{minipage}[t]{0.18\textwidth}
\vspace{0pt}\raggedleft\includegraphics[width=2.3cm,height=2.3cm,keepaspectratio]{photo.jpg}
\end{minipage}
```

## 4. Content & Tailoring Rules

### Career Summary
```latex
\section{Career Summary}
\begin{itemize}
\item [Bullet 1: 1-2 lines]
\item [Bullet 2: 1-2 lines]
\item [Bullet 3: 1-2 lines]
\end{itemize}
```
- Must be exactly 3 bullet points, highly tailored to the job description.

### Technical Skills & Visa
Include these exact sections, tailoring the `AI/ML` and `Development` bullets slightly if necessary to emphasize keywords from the job description:
```latex
\section{Technical Skills}
\begin{itemize}
\item \textbf{<GROUP_NAME>} -- <skills from technical_skills_groups in config/profile.json>
\end{itemize}

\section{Visa \& Language}
\begin{itemize}
\item \textbf{Language} -- <languages from config/profile.json>
\item \textbf{Work Authorization} -- <candidate.work_authorization from config/profile.json>
\end{itemize}
```

### Primary Employer Experience (CRITICAL)
- Preserve the exact structure of the most recent role from `experience` in `config/profile.json`, including any split between product and technical responsibilities.
- Do not cut sub-bullets to save space. Do not aggressively prune this section.

### Other Experience & Education
- The CV is permitted to be up to 2 pages long. Do not aggressively prune experience to force a 1-page fit.
- Include ALL roles listed under `experience` in `config/profile.json`.
- Always conclude with the `Education` and `Certifications` sections as found in `config/profile.json`.
