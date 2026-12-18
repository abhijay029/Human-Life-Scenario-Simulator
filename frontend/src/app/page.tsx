'use client'
import { useState, useRef } from 'react'
import type { PersonaSchema, SimMode, SimulationResponse, MultiverseResponse, DialogueTurn, SimulationStreamEvent } from '@/lib/types'
import { streamSimulation, streamMultiverse } from '@/lib/api'
import CharacterBuilder from '@/components/CharacterBuilder'
import KnowledgeSetup from '@/components/KnowledgeSetup'
import ScenarioSetup from '@/components/ScenarioSetup'
import SimulatingScreen from '@/components/SimulatingScreen'
import ResultsView from '@/components/ResultsView'
import { clsx } from 'clsx'
import { Users, BookOpen, Settings, BarChart2, Cpu } from 'lucide-react'
import type { KLPersona, KLTopic, KnowledgeConfig, Tone } from '@/lib/knowledgeLimiterApi'

// ── Step indicator ─────────────────────────────────────────────────────────

const STEPS = [
  { key: 'build', label: 'Characters', icon: Users },
  { key: 'scenario', label: 'Scenario', icon: Settings },
  { key: 'knowledge', label: 'Knowledge Profiles', icon: BookOpen },
  { key: 'results', label: 'Results', icon: BarChart2 },
]

function StepBar({ current }: { current: string }) {
  const idx = STEPS.findIndex((s) => s.key === current)
  return (
    <div className="flex flex-wrap items-center justify-center gap-y-1">
      {STEPS.map((step, i) => {
        const Icon = step.icon
        const isActive = i === idx
        const isDone = i < idx
        return (
            <div key={step.key} className="flex items-center">
            <div
              className={clsx(
                'flex items-center gap-2 px-4 py-2 text-xs font-mono tracking-wide transition-all duration-300',
                isActive && 'text-cyan',
                isDone && 'text-green-good',
                !isActive && !isDone && 'text-text-dim'
              )}
            >
              <div
                className={clsx(
                  'w-6 h-6 rounded-full border flex items-center justify-center transition-all',
                  isActive && 'border-cyan bg-cyan/10',
                  isDone && 'border-green-good bg-green-good/10',
                  !isActive && !isDone && 'border-border'
                )}
              >
                {isDone ? (
                  <span className="text-green-good text-[10px]">✓</span>
                ) : (
                  <Icon size={11} />
                )}
              </div>
              <span className="hidden sm:inline">{step.label}</span>
            </div>
            {i < STEPS.length - 1 && (
              <div className={clsx('w-8 h-px transition-all duration-500', i < idx ? 'bg-green-good/40' : 'bg-border')} />
            )}
          </div>
        )
      })}
    </div>
  )
}

// ── Default personas ───────────────────────────────────────────────────────

const DEFAULT_PERSONAS: PersonaSchema[] = [
  {
    name: 'Maya',
    age: 27,
    occupation: 'Graphic Designer',
    personality_traits: ['adventurous', 'optimistic', 'enthusiastic', 'independent'],
    values: ['personal growth', 'independence', 'friendship'],
    communication_style: 'energetic, quick-moving, and humorous when emotional',
    emotional_triggers: ['being made to feel selfish', 'feeling pressured to stay'],
    background:
      'Maya has always wanted to explore the world. She recently received an exciting graphic design job offer overseas and wants to share the news with Rohan while feeling genuinely supported.',
    goals: ['pursue the overseas opportunity', 'preserve her friendship with Rohan across the distance'],
  },
  {
    name: 'Rohan',
    age: 27,
    occupation: 'Schoolteacher',
    personality_traits: ['thoughtful', 'dependable', 'organized', 'loyal'],
    values: ['loyalty', 'shared experiences', 'long-lasting relationships'],
    communication_style: 'calm and thoughtful, with sarcasm when neglected',
    emotional_triggers: ['sudden changes', 'being treated as an afterthought', 'broken promises'],
    background:
      'Rohan prefers familiar surroundings and has secretly planned a weekend trip for the two friends. He wants Maya to understand how much their friendship means to him while finding a way to remain close.',
    goals: ['express how much the friendship matters', 'find a realistic way to stay close after Maya moves'],
  },
]

// ── Main App ───────────────────────────────────────────────────────────────

export default function Home() {
  const [step, setStep] = useState<'build' | 'scenario' | 'knowledge' | 'running' | 'results'>('build')
  const [personas, setPersonas] = useState<PersonaSchema[]>(DEFAULT_PERSONAS)
  const [knowledgeConfig, setKnowledgeConfig] = useState<KnowledgeConfig | undefined>()
  const [mode, setMode] = useState<SimMode>('single')
  const [scenario, setScenario] = useState(
    'Two childhood friends meet after several years at a small cafe. Maya has received an opportunity to move abroad for a dream job, while Rohan has secretly planned a weekend trip for them. They discuss their friendship, excitement about the future, and the difficulty of accepting that their lives may soon take different directions.'
  )
  const [decisionPoint, setDecisionPoint] = useState(
    'Maya decides to accept the overseas job offer and move abroad, even though it means leaving Rohan and their familiar friendship behind.'
  )
  const [decisionBranches, setDecisionBranches] = useState<string[]>([
    'Maya decides to accept the overseas job offer and move abroad, even though it means leaving Rohan and their familiar friendship behind.',
    'Maya decides to postpone accepting the offer until she has discussed the move with Rohan and considered how it will affect their friendship.',
    'Maya decides to prioritize her friendship before leaving: she asks Rohan to take the planned weekend trip together and make it a meaningful farewell experience.',
  ])
  const [maxTurns, setMaxTurns] = useState(4)
  const [tone, setTone] = useState<Tone>('discussion')
  // Topics generated for a specific set of scenario inputs (see topicsKey below).
  const [topicCache, setTopicCache] = useState<{ key: string; topics: KLTopic[] } | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [sessionId, setSessionId] = useState('')
  const [singleResult, setSingleResult] = useState<SimulationResponse | undefined>()
  const [multiverseResult, setMultiverseResult] = useState<MultiverseResponse | undefined>()
  const [liveDialogue, setLiveDialogue] = useState<DialogueTurn[]>([])
  const [liveBranches, setLiveBranches] = useState<Record<string, DialogueTurn[]>>({})

  // Guard against double-invocation (React Strict Mode / double-click)
  const isRunning = useRef(false)

  const handleRun = async () => {
    if (isRunning.current) return          // block if already in flight
    isRunning.current = true

    setError('')
    setLoading(true)
    setStep('running')
    setLiveDialogue([])
    setLiveBranches({})

    const sid = `sim_${Date.now().toString(36)}_${Math.random().toString(36).substring(2, 6)}`
    setSessionId(sid)

    try {
      if (mode === 'single') {
        await streamSimulation({
          personas,
          scenario,
          decision_point: decisionPoint,
          max_turns: maxTurns,
          store_memories: true,
          session_id: sid,
        }, (event: SimulationStreamEvent) => {
          if (event.type === 'dialogue_turn') {
            setLiveDialogue((previous) => [
              ...previous,
              { speaker: event.speaker, message: event.message },
            ])
          }
          if (event.type === 'completed') {
            setSingleResult(event.result as SimulationResponse)
          }
          if (event.type === 'error') throw new Error(event.message)
        })
        setMultiverseResult(undefined)
      } else {
        await streamMultiverse({
          personas,
          scenario,
          decision_branches: decisionBranches,
          max_turns: maxTurns,
          store_memories: true,
        }, (event: SimulationStreamEvent) => {
          if (event.type === 'dialogue_turn' && event.branch_id) {
            setLiveBranches((previous) => ({
              ...previous,
              [event.branch_id!]: [
                ...(previous[event.branch_id!] ?? []),
                { speaker: event.speaker, message: event.message },
              ],
            }))
          }
          if (event.type === 'completed') {
            setMultiverseResult(event.result as MultiverseResponse)
          }
          if (event.type === 'error') throw new Error(event.message)
        })
        setSingleResult(undefined)
      }
      setStep('results')
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Simulation failed'
      setError(msg)
      setStep('knowledge')
    } finally {
      setLoading(false)
      isRunning.current = false            // release lock
    }
  }

  const handleReset = () => {
    setStep('build')
    setSingleResult(undefined)
    setMultiverseResult(undefined)
    setLiveDialogue([])
    setLiveBranches({})
    setError('')
    isRunning.current = false
  }

  const displayStep = step === 'running' ? 'knowledge' : step

  const klPersonas: KLPersona[] = personas.map((p, idx) => ({
    id: `p_${idx}`,
    name: p.name,
    profession: p.occupation,
    personality: {
      traits: p.personality_traits,
      speech_style: p.communication_style,
      boundary_behavior: 'ask_back',
    },
    default_level: 'layperson',
    own_domain: p.occupation.toLowerCase().includes('engineer') ? 'engineering' : 'business',
    background_summary: p.background,
  }))

  // What the topic generator reads. If any of it changes, cached topics are discarded.
  const decisionPoints = mode === 'single' ? [decisionPoint] : decisionBranches
  const topicsKey = JSON.stringify({
    scenario,
    tone,
    decisionPoints,
    personas: klPersonas.map((p) => [p.name, p.profession, p.background_summary]),
  })

  return (
    <div className="min-h-screen grid-bg">
      {/* Top bar */}
      <header className="border-b border-border bg-panel/90 backdrop-blur-sm sticky top-0 z-50">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 min-h-14 py-2 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <div className="flex items-center gap-3">
            <div className="w-7 h-7 rounded bg-cyan/10 border border-cyan/30 flex items-center justify-center">
              <Cpu size={13} className="text-cyan" />
            </div>
            <div>
              <p className="text-xs font-display font-bold text-text-primary tracking-wide">
                HLSS
              </p>
              <p className="text-[9px] font-mono text-text-dim tracking-wider hidden sm:block">
                Human Life Scenario Simulator
              </p>
            </div>
          </div>

          {step !== 'running' && <div className="order-3 w-full md:order-none md:w-auto"><StepBar current={displayStep} /></div>}

          <div className="text-[10px] font-mono text-text-dim hidden sm:block">
            v0.4.0
          </div>
        </div>
      </header>

      {/* Main content */}
      <main className="max-w-6xl mx-auto px-4 sm:px-6 py-8 sm:py-10">
        {step === 'running' && (
          <SimulatingScreen
            mode={mode}
            decisionPoint={mode === 'single' ? decisionPoint : scenario}
            liveDialogue={liveDialogue}
            liveBranches={liveBranches}
          />
        )}

        {step === 'build' && (
          <CharacterBuilder
            personas={personas}
            onChange={setPersonas}
            onNext={() => setStep('scenario')}
          />
        )}

        {step === 'scenario' && (
          <ScenarioSetup
            personas={personas}
            mode={mode}
            onModeChange={setMode}
            scenario={scenario}
            onScenarioChange={setScenario}
            decisionPoint={decisionPoint}
            onDecisionPointChange={setDecisionPoint}
            decisionBranches={decisionBranches}
            onDecisionBranchesChange={setDecisionBranches}
            tone={tone}
            onToneChange={setTone}
            onBack={() => setStep('build')}
            onNext={() => {
              setError('')
              setStep('knowledge')
            }}
          />
        )}

        {step === 'knowledge' && (
          <KnowledgeSetup
            personas={klPersonas}
            scenarioId="scenario_active"
            scenarioDescription={scenario}
            decisionPoints={decisionPoints}
            tone={tone}
            mode={mode}
            inputKey={topicsKey}
            cachedTopics={topicCache}
            onTopicsChange={(key, topics) => setTopicCache({ key, topics })}
            maxTurns={maxTurns}
            onMaxTurnsChange={setMaxTurns}
            running={loading}
            runError={error}
            onBack={() => {
              setError('')
              setStep('scenario')
            }}
            onRun={(cfg) => {
              if (cfg) setKnowledgeConfig(cfg)
              handleRun()
            }}
          />
        )}

        {step === 'results' && (
          <ResultsView
            mode={mode}
            singleResult={singleResult}
            multiverseResult={multiverseResult}
            onReset={handleReset}
            sessionId={sessionId || singleResult?.session_id}
          />
        )}
      </main>

      {/* Footer */}
      <footer className="border-t border-border mt-16 py-6 px-4">
        <p className="text-center text-[10px] font-mono text-text-dim tracking-wider leading-relaxed">
          HUMAN LIFE SCENARIO SIMULATOR
        </p>
      </footer>
    </div>
  )
}
