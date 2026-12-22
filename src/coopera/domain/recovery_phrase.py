# Copyright 2026 Leonardo Pequeno Reis
# SPDX-License-Identifier: Apache-2.0

"""Frase-senha de recuperação gerada pelo programa (22/12/2026).

Sete palavras diferentes, sorteadas de uma lista própria de 512, dão quase 63 bits. Somados ao custo do ``scrypt``, eles
bastam contra quem achar o pendrive e puder testar frases sem limite. Uma frase inventada pela pessoa
não daria essa garantia, por isso não há campo para escolhê-la.

A lista tem palavras comuns, sem acento, e as quatro primeiras letras nunca se repetem: isso evita
troca ao copiar do papel e permite apontar a palavra digitada errada.
"""

from __future__ import annotations

import secrets

PHRASE_WORDS = 7

_WORD_LIST = """
abelha abrigo adubo agenda agosto agulha ajuda alface altura aluno amigo amora anel animal antena anzol
apito arado arame areia argila aroma arroz artigo assado atalho aurora aveia azeite babosa bacia bairro
balaio balde bambu banana barco batata beleza bigode bloco boiada bolsa boneca bosque botina brasa brejo
brisa broto buraco buriti busca buzina cabana cabelo cacau calado campo canela canoa capim carro cartaz
casaco cavalo cebola cedro centro cereal cesta chave cheiro chuva cidade cinema cinto circo cocada
coelho cofre colher colina comida concha copo coral corda coruja couro cravo creme crina crista cuia
curral dado dama debate dedal degrau dente dezena disco divisa doce dono drama dupla ecoar embira empada
ensaio enxada erva escada escola escuro esfera etapa facho farol feira festa fibra figo figura filtro
firme fivela flauta flecha folha fonte forno fralda frango frasco frente fronha fruta funil gado gaiola
gaita galinha galope garapa garfo garimpo garoa gasto gaveta geada geleia gemada gente gibi ginga girafa
goiaba gola gorro gota grama granizo graveto grelha grilo gruta guardar harpa hoje honesto horario hotel
humor idioma iglu ilha imagem imbuia incenso inseto inteiro inverno isca isopor jaca jambo janela jantar
jardim jarra jasmim jeito jiboia joelho jogada jornada jovem jubileu juiz julho jumento junho juriti
justo juta ladeira lagarta lagoa lancha laranja lareira largo lasanha lavoura legume lembrar lenha leque
letra leveza licor limpeza lindo linha lista litoral livro lobo lona longe lontra louro lousa lupa luva
macaco madeira magia maio malha manada manga mapa margem marmita marreco martelo mata maxixe medalha
meia melodia menino mercado mesa metal milagre milho mimosa mineiro minuto mirante mistura mochila
moderno moeda moinho moldura momento moqueca morango morcego moringa mosaico motor muralha musgo nadador
namoro narina navio neblina nervura neve ninho nobre noite norte novela novilho nuvem oceano oficina
olaria oleiro olhar ombro onda opala orelha orgulho orvalho ostra ouro outono ovelha pacote padaria
pamonha panela pano parede pastel pedra peixe pena pente pepino pequi perfume pessoa piano pijama pilha
pimenta pincel pintura pipoca piscina pitanga planeta poeira poema poleiro pomar pomba ponte popular
posto pote pouso povoado praia prato prego produto pudim pupunha quadro quarto queijo querido quiabo
quintal raiz ramal raposa rastro rebanho receita rede reflexo regador reino remanso remo renda repolho
reserva resina retrato revista riacho rima risada ritmo robalo roda rodovia rolinha romance ronda
roseira roteiro rotina roupa rubi rumo rural sacola safira sagui saleiro salsa saltar samba sapato
saudade seiva selva semana semente sereno seringa serra sete sexta silo simples sino siri sistema
sobrado soja soldado solo sombra sonho sopa sorriso sorte sossego suave subida suco suspiro taioba
talher tambor tampa tapete tapioca tarde tarefa tatu taxi teatro tecido telhado tempero tenda terra
tesouro teto tigela tijolo tinta tipoia toalha tocha tomate torta treino tribo trigo trilha tucano
tulipa turma tutano ubaia umbu umidade urna urubu urucum usina vaca vaga valente valsa vapor varanda
varinha vazante vela veleiro veludo vento verde vereda vestido viagem vibrar vida video vidro vigia vila
vinagre viola virada visita vitrine viveiro vizinho voador volante volta vontade xadrez xarope xisto
zabumba zebra zelador zinco zoeira
"""
WORDS: tuple[str, ...] = tuple(_WORD_LIST.split())
_KNOWN = frozenset(WORDS)


def generate_recovery_phrase() -> str:
    """Sorteia uma frase nova, sem repetir palavra, com o gerador seguro do sistema."""
    return " ".join(secrets.SystemRandom().sample(WORDS, PHRASE_WORDS))


def describe_typing_problem(normalized_phrase: str) -> str | None:
    """Diz o que parece errado numa frase digitada da folha, ou ``None`` se o formato está certo.

    Só compara com a lista pública de palavras: não revela nada sobre a frase certa. Recebe a frase
    já normalizada (minúsculas, sem acentos).
    """
    words = normalized_phrase.split()
    for position, word in enumerate(words, start=1):
        if word not in _KNOWN:
            return f"Confira a palavra {position}: \"{word}\" não é uma palavra usada nas folhas."
    if len(words) != PHRASE_WORDS:
        return f"A frase-senha tem {PHRASE_WORDS} palavras, e aqui há {len(words)}."
    return None
