import asyncio
import websockets
import json
import random
import http.server
import threading
import os

# ========== 配置 ==========
WS_HOST = '0.0.0.0'
WS_PORT = 8765       # WebSocket 端口
HTTP_PORT = 8080     # 网页端口

# ========== 扑克牌定义 ==========
SUITS = ['♠', '♥', '♦', '♣']
RANKS = ['2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K', 'A']
RANK_VALUES = {r: i for i, r in enumerate(RANKS)}  # 2=0, 3=1, ..., A=12

def create_deck():
    deck = [f"{r}{s}" for s in SUITS for r in RANKS]
    random.shuffle(deck)
    return deck


# ========== 牌力评估系统 ==========
from itertools import combinations

def parse_card(card_str):
    """解析牌面字符串，返回 (rank_value, suit)"""
    for s in SUITS:
        if card_str.endswith(s):
            rank_str = card_str[:-len(s)]
            return RANK_VALUES[rank_str], s
    return 0, '?'

# 牌型等级（越大越好）
HAND_RANKS = {
    'high_card': 0,
    'one_pair': 1,
    'two_pair': 2,
    'three_of_a_kind': 3,
    'straight': 4,
    'flush': 5,
    'full_house': 6,
    'four_of_a_kind': 7,
    'straight_flush': 8,
    'royal_flush': 9,
}

HAND_NAMES = {
    'high_card': '高牌',
    'one_pair': '一对',
    'two_pair': '两对',
    'three_of_a_kind': '三条',
    'straight': '顺子',
    'flush': '同花',
    'full_house': '葫芦',
    'four_of_a_kind': '四条',
    'straight_flush': '同花顺',
    'royal_flush': '皇家同花顺',
}

def evaluate_five(cards_5):
    """
    评估5张牌的牌型，返回 (hand_rank, tiebreakers, hand_name)
    tiebreakers 是一个元组，用于在同等牌型时比较大小
    """
    parsed = [parse_card(c) for c in cards_5]
    ranks = sorted([r for r, s in parsed], reverse=True)
    suits = [s for r, s in parsed]

    # 统计点数频率
    from collections import Counter
    rank_counts = Counter(ranks)
    # 按 (频率降序, 点数降序) 排列
    sorted_by_freq = sorted(rank_counts.items(), key=lambda x: (x[1], x[0]), reverse=True)

    is_flush = len(set(suits)) == 1

    # 检查顺子
    unique_ranks = sorted(set(ranks), reverse=True)
    is_straight = False
    straight_high = 0

    if len(unique_ranks) == 5:
        if unique_ranks[0] - unique_ranks[4] == 4:
            is_straight = True
            straight_high = unique_ranks[0]
        # A-2-3-4-5 小顺子 (wheel)
        elif unique_ranks == [12, 3, 2, 1, 0]:
            is_straight = True
            straight_high = 3  # 5高顺子

    freq_pattern = sorted([c for _, c in sorted_by_freq], reverse=True)

    if is_straight and is_flush:
        if straight_high == 12:  # A高同花顺 = 皇家同花顺
            return (HAND_RANKS['royal_flush'], (straight_high,), 'royal_flush')
        return (HAND_RANKS['straight_flush'], (straight_high,), 'straight_flush')

    if freq_pattern == [4, 1]:
        four_rank = sorted_by_freq[0][0]
        kicker = sorted_by_freq[1][0]
        return (HAND_RANKS['four_of_a_kind'], (four_rank, kicker), 'four_of_a_kind')

    if freq_pattern == [3, 2]:
        three_rank = sorted_by_freq[0][0]
        pair_rank = sorted_by_freq[1][0]
        return (HAND_RANKS['full_house'], (three_rank, pair_rank), 'full_house')

    if is_flush:
        return (HAND_RANKS['flush'], tuple(ranks), 'flush')

    if is_straight:
        return (HAND_RANKS['straight'], (straight_high,), 'straight')

    if freq_pattern == [3, 1, 1]:
        three_rank = sorted_by_freq[0][0]
        kickers = sorted([r for r, c in sorted_by_freq if c == 1], reverse=True)
        return (HAND_RANKS['three_of_a_kind'], (three_rank,) + tuple(kickers), 'three_of_a_kind')

    if freq_pattern == [2, 2, 1]:
        pairs = sorted([r for r, c in sorted_by_freq if c == 2], reverse=True)
        kicker = [r for r, c in sorted_by_freq if c == 1][0]
        return (HAND_RANKS['two_pair'], (pairs[0], pairs[1], kicker), 'two_pair')

    if freq_pattern == [2, 1, 1, 1]:
        pair_rank = sorted_by_freq[0][0]
        kickers = sorted([r for r, c in sorted_by_freq if c == 1], reverse=True)
        return (HAND_RANKS['one_pair'], (pair_rank,) + tuple(kickers), 'one_pair')

    return (HAND_RANKS['high_card'], tuple(ranks), 'high_card')


def best_hand(hand, community_cards):
    """
    从2张手牌 + 5张公共牌中，选出最佳5张组合
    返回 (hand_rank, tiebreakers, hand_name, best_combo)
    """
    all_cards = hand + community_cards
    best = None
    best_combo = None
    for combo in combinations(all_cards, 5):
        result = evaluate_five(list(combo))
        if best is None or (result[0], result[1]) > (best[0], best[1]):
            best = result
            best_combo = list(combo)
    if best is None:
        return None
    return (best[0], best[1], best[2], best_combo)


def determine_winners(room_players, active_wss, community_cards):
    """
    确定所有并列赢家。
    返回 (winner_wss_list, hand_name, best_result)
    """
    best_result = None
    winners = []
    winner_hand_name = ""

    for ws in active_wss:
        player = room_players[ws]
        if player["is_fold"]:
            continue
        result = best_hand(player["hand"], community_cards)
        if result is None:
            continue
        if best_result is None or (result[0], result[1]) > (best_result[0], best_result[1]):
            best_result = result
            winners = [ws]
            winner_hand_name = HAND_NAMES.get(result[2], result[2])
        elif (result[0], result[1]) == (best_result[0], best_result[1]):
            winners.append(ws)

    return winners, winner_hand_name, best_result


def settle_pot(room):
    """
    结算奖池（含边池 + 平局分钱）。
    返回 [(winner_names_str, hand_name, win_amount), ...]
    """
    active = [c for c in room.active_players if not room.players[c]["is_fold"]]
    if not active:
        return []

    # 如果只剩一个人（其他人弃牌），直接拿走全部奖池
    if len(active) == 1:
        winner = room.players[active[0]]
        win_amount = room.pot
        winner["chips"] += win_amount
        room.pot = 0
        return [(winner["name"], "", win_amount)]

    # 确定赢家（可能多个并列）
    winner_wss, hand_name, _ = determine_winners(room.players, active, room.community_cards)
    if not winner_wss:
        return []

    num_winners = len(winner_wss)
    # 找到赢家中最小的 total_bet（边池限制）
    min_winner_bet = min(room.players[ws]["total_bet"] for ws in winner_wss)

    # 边池计算：每个赢家最多能从每个玩家那里赢取与自己投入等额的金额
    win_pool = 0
    all_participants = list(room.join_order)
    for ws in all_participants:
        p = room.players[ws]
        contribution = min(p["total_bet"], min_winner_bet)
        win_pool += contribution

    # 多余的筹码退还给各自的主人
    for ws in all_participants:
        p = room.players[ws]
        if p["total_bet"] > min_winner_bet:
            excess = p["total_bet"] - min_winner_bet
            p["chips"] += excess

    # 平分奖池
    each_amount = win_pool // num_winners
    remainder = win_pool % num_winners  # 无法整除的余数给第一个赢家

    results = []
    for i, ws in enumerate(winner_wss):
        amount = each_amount + (remainder if i == 0 else 0)
        room.players[ws]["chips"] += amount
        results.append((room.players[ws]["name"], hand_name, amount))

    room.pot = 0
    return results


def build_game_result(room, settle_results):
    """
    构建游戏结算结果，用于广播给所有玩家。
    返回一个 dict，包含每个玩家的牌力信息。
    """
    winner_names = set(name for name, _, _ in settle_results)
    players_result = []

    for ws in room.join_order:
        p = room.players[ws]
        info = {
            "name": p["name"],
            "hand": p["hand"],
            "is_fold": p.get("is_fold", False),
            "is_winner": p["name"] in winner_names,
            "chips": p["chips"],
            "total_bet": p.get("total_bet", 0),
        }

        # 评估牌型（需要有手牌和公共牌）
        if p["hand"] and room.community_cards and not p.get("is_fold", False):
            result = best_hand(p["hand"], room.community_cards)
            if result:
                info["hand_name"] = HAND_NAMES.get(result[2], result[2])
                info["hand_rank"] = result[0]
                info["best_combo"] = result[3]
            else:
                info["hand_name"] = "未知"
                info["hand_rank"] = 0
                info["best_combo"] = []
        elif p.get("is_fold", False):
            info["hand_name"] = "弃牌"
            info["hand_rank"] = -1
            info["best_combo"] = []
        else:
            info["hand_name"] = ""
            info["hand_rank"] = 0
            info["best_combo"] = []

        # 赢家的具体赢额
        for wn, wh, wa in settle_results:
            if wn == p["name"]:
                info["win_amount"] = wa
                if wh:
                    info["hand_name"] = wh
                break

        players_result.append(info)

    # 按牌力降序排列（赢家在前）
    players_result.sort(key=lambda x: (x["is_winner"], x.get("hand_rank", 0)), reverse=True)

    return {
        "type": "game_result",
        "community_cards": room.community_cards,
        "players": players_result,
    }

# ========== 游戏房间 ==========
class GameRoom:
    def __init__(self):
        self.players = {}
        self.join_order = []
        self.owner_ws = None
        self.deck = []
        self.community_cards = []
        self.pot = 0
        self.game_started = False
        self.phase = "waiting"
        self.current_turn = 0
        self.small_blind = 10
        self.big_blind = 20
        self.dealer_index = 0
        self.active_players = []
        self.acted_players = set()
        self.player_accounts = {}  # {name: chips} 记录断线玩家的筹码

    def add_player(self, ws, name):
        # 继承断线重连前的筹码，如果没记录过，则初始1000
        chips = self.player_accounts.get(name, 1000)
        self.players[ws] = {
            "name": name,
            "hand": [],
            "chips": chips,
            "is_fold": self.game_started,  # 游戏中途加入直接标记为弃牌，等待下局
            "current_bet": 0,
            "total_bet": 0
        }
        self.join_order.append(ws)
        if self.owner_ws is None:
            self.owner_ws = ws
            return True
        return False

    def remove_player(self, ws):
        if ws in self.players:
            # 离开时将剩余筹码存下，以便重连恢复
            name = self.players[ws]["name"]
            self.player_accounts[name] = self.players[ws]["chips"]
            del self.players[ws]
        
        if ws in self.join_order:
            self.join_order.remove(ws)
            
        if ws == self.owner_ws:
            if self.join_order:
                self.owner_ws = self.join_order[0]
                new_owner = self.owner_ws
            else:
                self.owner_ws = None
                new_owner = None
        else:
            new_owner = None
            
        if ws in self.active_players:
            self.active_players.remove(ws)
        self.acted_players.discard(ws)
        
        return new_owner

    def start_game(self):
        if len(self.join_order) < 2:
            return False, "至少需要2名玩家才能开始游戏！"

        # 检查筹码为0的玩家
        eligible = [ws for ws in self.join_order if self.players[ws]["chips"] > 0]
        broke_players = [self.players[ws]["name"] for ws in self.join_order if self.players[ws]["chips"] <= 0]
        if len(eligible) < 2:
            return False, f"筹码不足的玩家无法参与，有效玩家不足2人！请筹码为0的玩家重新加入房间。"

        self.game_started = True
        self.phase = "preflop"
        self.deck = create_deck()
        self.community_cards = []
        self.pot = 0

        # 只有筹码>0的玩家参与游戏
        self.active_players = list(eligible)
        for ws in self.join_order:
            self.players[ws]["hand"] = []
            self.players[ws]["is_fold"] = ws not in eligible  # 筹码为0的直接标记为弃牌
            self.players[ws]["current_bet"] = 0
            self.players[ws]["total_bet"] = 0

        # 只给参与的玩家发牌
        for _ in range(2):
            for ws in eligible:
                self.players[ws]["hand"].append(self.deck.pop())

        num_eligible = len(eligible)
        # dealer_index 需要在eligible范围内
        dealer_idx = self.dealer_index % num_eligible
        sb_index = (dealer_idx + 1) % num_eligible
        bb_index = (dealer_idx + 2) % num_eligible

        sb_ws = eligible[sb_index]
        bb_ws = eligible[bb_index]

        # 盲注扣除，防止筹码变负
        sb_amount = min(self.small_blind, self.players[sb_ws]["chips"])
        bb_amount = min(self.big_blind, self.players[bb_ws]["chips"])
        self.players[sb_ws]["chips"] -= sb_amount
        self.players[sb_ws]["current_bet"] = sb_amount
        self.players[sb_ws]["total_bet"] = sb_amount
        self.players[bb_ws]["chips"] -= bb_amount
        self.players[bb_ws]["current_bet"] = bb_amount
        self.players[bb_ws]["total_bet"] = bb_amount
        self.pot = sb_amount + bb_amount

        self.acted_players = set()
        # 找到大盲注后的下一个有效玩家
        self.current_turn = 0  # 临时值
        # 在 join_order 中找到 bb_ws 的索引，然后找下一个有效玩家
        bb_join_idx = self.join_order.index(bb_ws)
        self._set_next_active_turn(bb_join_idx)

        broke_msg = ""
        if broke_players:
            broke_msg = f"（{', '.join(broke_players)} 筹码为0，本局无法参与）"
        return True, f"游戏开始！{broke_msg}"

    def deal_community_cards(self):
        if self.phase == "preflop":
            self.phase = "flop"
            for _ in range(3):
                self.community_cards.append(self.deck.pop())
        elif self.phase == "flop":
            self.phase = "turn"
            self.community_cards.append(self.deck.pop())
        elif self.phase == "turn":
            self.phase = "river"
            self.community_cards.append(self.deck.pop())
        elif self.phase == "river":
            self.phase = "showdown"

        for ws in self.active_players:
            self.players[ws]["current_bet"] = 0
        self.acted_players = set()
        self._set_next_active_turn(self.dealer_index)
        return self.phase

    def _set_next_active_turn(self, start_index):
        num = len(self.join_order)
        for i in range(1, num + 1):
            idx = (start_index + i) % num
            ws = self.join_order[idx]
            if ws in self.active_players and not self.players[ws]["is_fold"] and self.players[ws]["chips"] > 0:
                self.current_turn = idx
                return
        self.current_turn = -1

    def player_action(self, ws, action, amount=0):
        player = self.players.get(ws)
        if not player:
            return False, "玩家不存在"

        self.acted_players.add(ws)

        if action == "fold":
            player["is_fold"] = True
            if ws in self.active_players:
                self.active_players.remove(ws)
            self.acted_players.discard(ws)
            remaining = [c for c in self.active_players if not self.players[c]["is_fold"]]
            if len(remaining) == 1:
                self.phase = "showdown"
                return True, "only_one_left"

        elif action == "call":
            max_bet = max(self.players[c]["current_bet"] for c in self.active_players)
            call_amount = max_bet - player["current_bet"]
            if call_amount > player["chips"]:
                call_amount = player["chips"]
            player["chips"] -= call_amount
            player["current_bet"] += call_amount
            player["total_bet"] += call_amount
            self.pot += call_amount

        elif action == "raise":
            max_bet = max(self.players[c]["current_bet"] for c in self.active_players)
            # 最小加注：至少要跟到 max_bet，再加上至少 5 的增量
            min_raise_to = max_bet + 5  # 加注后的最小总下注
            # amount 是玩家想要加注到的总额（current_bet + 新投入的筹码）
            raise_to = amount
            if raise_to < min_raise_to:
                raise_to = min_raise_to
            # 实际需要投入的筹码
            actual_cost = raise_to - player["current_bet"]
            if actual_cost > player["chips"]:
                actual_cost = player["chips"]
            if actual_cost <= 0:
                return False, "加注金额无效"
            player["chips"] -= actual_cost
            player["current_bet"] += actual_cost
            player["total_bet"] += actual_cost
            self.pot += actual_cost
            self.acted_players = {ws}

        elif action == "check":
            max_bet = max(self.players[c]["current_bet"] for c in self.active_players)
            if player["current_bet"] < max_bet:
                call_amount = max_bet - player["current_bet"]
                if call_amount > player["chips"]:
                    call_amount = player["chips"]
                player["chips"] -= call_amount
                player["current_bet"] += call_amount
                player["total_bet"] += call_amount
                self.pot += call_amount

        elif action == "allin":
            allin_amount = player["chips"]
            player["current_bet"] += allin_amount
            player["total_bet"] += allin_amount
            self.pot += allin_amount
            player["chips"] = 0
            # All-in 相当于一个大加注，重置已行动玩家
            self.acted_players = {ws}

        # 检查是否所有未弃牌玩家都已经没有筹码（全部 all-in）
        if self._all_players_allin():
            return True, "all_allin"

        self._advance_turn()
        return True, "ok"

    def _all_players_allin(self):
        """检查所有未弃牌的活跃玩家是否都已经没有筹码（全部 all-in）"""
        active = [c for c in self.active_players if not self.players[c]["is_fold"]]
        if len(active) <= 1:
            return False
        # 至少有一个人 all-in（筹码为0），且最多只有一个人还有筹码
        players_with_chips = [c for c in active if self.players[c]["chips"] > 0]
        # 所有人都没筹码了，或者只剩一个人有筹码但 bet 已经匹配
        if len(players_with_chips) == 0:
            return True
        if len(players_with_chips) == 1:
            # 如果只剩一个人有筹码，且他的下注已经 >= 最大下注，也算完成
            ws = players_with_chips[0]
            max_bet = max(self.players[c]["current_bet"] for c in active)
            if self.players[ws]["current_bet"] >= max_bet and ws in self.acted_players:
                return True
        return False

    def deal_remaining_community_cards(self):
        """一次性发完所有剩余的公共牌（用于 all-in 时直接开牌）"""
        if self.phase == "preflop":
            for _ in range(3):
                self.community_cards.append(self.deck.pop())
        if self.phase in ["preflop", "flop"]:
            self.community_cards.append(self.deck.pop())
        if self.phase in ["preflop", "flop", "turn"]:
            self.community_cards.append(self.deck.pop())
        self.phase = "showdown"

    def _advance_turn(self):
        num = len(self.join_order)
        for i in range(1, num + 1):
            idx = (self.current_turn + i) % num
            ws = self.join_order[idx]
            if ws in self.active_players and not self.players[ws]["is_fold"] and self.players[ws]["chips"] > 0:
                self.current_turn = idx
                return
        self.current_turn = -1

    def is_round_complete(self):
        active = [c for c in self.active_players if not self.players[c]["is_fold"]]
        if len(active) <= 1:
            return True
            
        max_bet = max((self.players[c]["current_bet"] for c in active), default=0)
        
        for c in active:
            p = self.players[c]
            # 如果玩家已经 all-in，不需要继续行动
            if p["chips"] == 0:
                continue
            # 否则，玩家必须已经行动过，且下注等于最大下注
            if c not in self.acted_players or p["current_bet"] < max_bet:
                return False
                
        return True

    def get_game_state(self, for_ws=None, show_all_hands=False):
        players_info = []
        for ws in self.join_order:
            p = self.players[ws]
            info = {
                "name": p["name"],
                "chips": p["chips"],
                "is_fold": p["is_fold"],
                "current_bet": p["current_bet"],
                "is_owner": ws == self.owner_ws,
                "card_count": len(p["hand"]),
            }
            if ws == for_ws or self.phase == "showdown" or show_all_hands:
                info["hand"] = p["hand"]
            else:
                info["hand"] = ["🂠", "🂠"]
            players_info.append(info)

        current_player_name = ""
        if 0 <= self.current_turn < len(self.join_order):
            current_ws = self.join_order[self.current_turn]
            current_player_name = self.players[current_ws]["name"]

        max_bet = 0
        if self.active_players:
            max_bet = max(self.players[c]["current_bet"] for c in self.active_players if c in self.players)

        return {
            "type": "game_state",
            "phase": self.phase,
            "community_cards": self.community_cards,
            "pot": self.pot,
            "players": players_info,
            "current_turn": current_player_name,
            "small_blind": self.small_blind,
            "big_blind": self.big_blind,
            "max_bet": max_bet,
        }


# ========== WebSocket 服务器 ==========
rooms = {str(i): GameRoom() for i in range(1, 21)}
connected_clients = set()
client_rooms = {}  # ws -> room_id 映射

async def send_to(ws, data_dict):
    try:
        await ws.send(json.dumps(data_dict, ensure_ascii=False))
    except:
        pass

async def broadcast(room_id, data_dict, exclude=None):
    room = rooms.get(room_id)
    if not room:
        return
    for ws in list(room.join_order):
        if ws != exclude:
            await send_to(ws, data_dict)

async def broadcast_game_state(room_id, show_all_hands=False):
    room = rooms.get(room_id)
    if not room: return
    for ws in list(room.join_order):
        state = room.get_game_state(for_ws=ws, show_all_hands=show_all_hands)
        await send_to(ws, state)

async def broadcast_player_list(room_id):
    room = rooms.get(room_id)
    if not room: return
    players = []
    for ws in room.join_order:
        if ws in room.players:
            p = room.players[ws]
            players.append({
                "name": p["name"],
                "chips": p["chips"],
                "is_owner": ws == room.owner_ws
            })
    await broadcast(room_id, {"type": "player_list", "players": players})

async def handle_game_progress(room_id, room, result):
    if result == "only_one_left":
        # 把桌面剩余公共牌全部发完，让所有人参考
        room.deal_remaining_community_cards()
        await broadcast(room_id, {
            "type": "chat",
            "sender": "系统",
            "content": f"📣 其余玩家已弃牌，继续发完公共牌: {' '.join(room.community_cards)}"
        })
        # 以 showdown 状态广播，让所有人看到手牌 + 公共牌
        room.phase = "showdown"
        await broadcast_game_state(room_id, show_all_hands=True)
        # 等待翻牌动画播放完毕
        await asyncio.sleep(2)
        # 结算（含边池退还）
        results = settle_pot(room)
        for name, hand, amount in results:
            msg = f"🏆 {name} 获胜！赢得 {amount} 筹码！"
            await broadcast(room_id, {"type": "chat", "sender": "系统", "content": msg})
        game_result_msg = build_game_result(room, results)
        room.game_started = False
        room.phase = "waiting"
        await broadcast(room_id, game_result_msg)
        await broadcast_game_state(room_id, show_all_hands=True)

    elif result == "all_allin":
        room.deal_remaining_community_cards()
        await broadcast(room_id, {
            "type": "chat",
            "sender": "系统",
            "content": f"🔥 所有玩家 ALL IN！直接开牌！公共牌: {' '.join(room.community_cards)}"
        })
        await broadcast(room_id, {
            "type": "chat",
            "sender": "系统",
            "content": "🎯 摊牌！所有玩家亮牌！"
        })
        # 以 showdown 状态广播，展示所有手牌 + 翻牌动画
        await broadcast_game_state(room_id)
        # 等待翻牌动画播放完毕
        await asyncio.sleep(2)
        # 结算（含边池退还）
        results = settle_pot(room)
        for name, hand, amount in results:
            msg = f"🏆 {name} 以【{hand}】获胜！赢得 {amount} 筹码！"
            await broadcast(room_id, {"type": "chat", "sender": "系统", "content": msg})
        game_result_msg = build_game_result(room, results)
        room.game_started = False
        room.phase = "waiting"
        await broadcast(room_id, game_result_msg)
        await broadcast_game_state(room_id, show_all_hands=True)

    elif room.is_round_complete():
        if room.phase == "river" or room.phase == "showdown":
            room.phase = "showdown"
            await broadcast(room_id, {
                "type": "chat",
                "sender": "系统",
                "content": "🎯 摊牌！所有玩家亮牌！"
            })
            # 以 showdown 状态广播，展示所有手牌 + 翻牌动画
            await broadcast_game_state(room_id)
            # 等待翻牌动画播放完毕
            await asyncio.sleep(2)
            # 结算（含边池退还）
            results = settle_pot(room)
            for name, hand, amount in results:
                msg = f"🏆 {name} 以【{hand}】获胜！赢得 {amount} 筹码！"
                await broadcast(room_id, {"type": "chat", "sender": "系统", "content": msg})
            game_result_msg = build_game_result(room, results)
            room.game_started = False
            room.phase = "waiting"
            await broadcast(room_id, game_result_msg)
            await broadcast_game_state(room_id, show_all_hands=True)
        else:
            new_phase = room.deal_community_cards()
            phase_name = {
                "flop": "翻牌 🃏🃏🃏",
                "turn": "转牌 🃏",
                "river": "河牌 🃏",
            }.get(new_phase, new_phase)
            await broadcast(room_id, {
                "type": "chat",
                "sender": "系统",
                "content": f"📣 进入 {phase_name} 阶段！公共牌: {' '.join(room.community_cards)}"
            })
            await broadcast_game_state(room_id)

    else:
        await broadcast_game_state(room_id)

async def handle_client(websocket):
    connected_clients.add(websocket)
    print(f"[新连接] 客户端连接")

    try:
        async for message in websocket:
            try:
                msg = json.loads(message)
                msg_type = msg.get("type")
                room_id = msg.get("room_id", "1") # 默认进入1号房间

                room = rooms.get(str(room_id))
                if not room:
                    await send_to(websocket, {"type": "error", "message": "房间不存在！"})
                    continue

                print(f"[收到消息 - 房间{room_id}] {msg}")

                if msg_type == "join":
                    client_rooms[websocket] = str(room_id)
                    name = msg.get("name", "匿名玩家")
                    is_owner = room.add_player(websocket, name)

                    await send_to(websocket, {
                        "type": "join_result",
                        "success": True,
                        "is_owner": is_owner,
                        "name": name,
                        "message": "你是房主！可以点击'开始游戏'" if is_owner else "等待房主开始游戏..."
                    })

                    await broadcast(str(room_id), {
                        "type": "chat",
                        "sender": "系统",
                        "content": f"🎉 {name} 加入了房间！" + (" (房主)" if is_owner else "")
                    })
                    await broadcast_player_list(str(room_id))

                elif msg_type == "start_game":
                    if websocket != room.owner_ws:
                        await send_to(websocket, {"type": "error", "message": "只有房主才能开始游戏！"})
                        continue

                    success, result_msg = room.start_game()
                    if not success:
                        await send_to(websocket, {"type": "error", "message": result_msg})
                        continue

                    await broadcast(str(room_id), {
                        "type": "chat",
                        "sender": "系统",
                        "content": "🃏 游戏开始！已发底牌，请查看你的手牌。"
                    })
                    await broadcast_game_state(str(room_id))

                elif msg_type == "player_action":
                    action = msg.get("action")
                    amount = msg.get("amount", 0)
                    success, result = room.player_action(websocket, action, amount)

                    if success:
                        player_name = room.players[websocket]["name"]
                        action_text = {
                            "fold": "弃牌 🚫",
                            "call": "跟注 ✅",
                            "raise": f"加注 {amount} 💰",
                            "check": "过牌 ✋",
                            "allin": "全押 ALL IN 🔥"
                        }.get(action, action)

                        await broadcast(str(room_id), {
                            "type": "chat",
                            "sender": "系统",
                            "content": f"📢 {player_name} 选择了 {action_text}"
                        })

                        await handle_game_progress(str(room_id), room, result)
                elif msg_type == "chat":
                    await broadcast(str(room_id), msg)

                elif msg_type == "play_audio":
                    import time
                    player_info = room.players.get(websocket)
                    if player_info:
                        current_time = time.time()
                        last_time = player_info.get("last_audio_time", 0)
                        if current_time - last_time < 5:
                            await send_to(websocket, {"type": "chat", "sender": "系统", "content": "频率太高啦，请等待 5 秒后再发语音~"})
                            continue
                        player_info["last_audio_time"] = current_time
                    await broadcast(str(room_id), msg)

                elif msg_type == "new_round":
                    if websocket == room.owner_ws:
                        room.dealer_index = (room.dealer_index + 1) % len(room.join_order)
                        success, result_msg = room.start_game()
                        if not success:
                            await send_to(websocket, {"type": "error", "message": result_msg})
                            continue

                        await broadcast(str(room_id), {
                            "type": "chat",
                            "sender": "系统",
                            "content": "🃏 新一局开始！"
                        })
                        await broadcast_game_state(str(room_id))

            except json.JSONDecodeError:
                print("[错误] 非法JSON")
            except Exception as e:
                print(f"[错误] {e}")
                import traceback
                traceback.print_exc()

    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        room_id = client_rooms.get(websocket)
        if room_id:
            room = rooms.get(room_id)
            if room:
                # 玩家断开
                player_info = room.players.get(websocket)
                player_name = player_info["name"] if player_info else "未知"
                
                # 掉线自动弃牌并推进进度
                if room.game_started and player_info and not player_info.get("is_fold"):
                    # 只有他在活跃或者曾经行动过才有可能是进行中
                    success, result = room.player_action(websocket, "fold")
                    if success:
                        # 触发断线弃牌广播并结算
                        await broadcast(str(room_id), {"type": "chat", "sender": "系统", "content": f"📢 {player_name} 掉线，自动弃牌 🚫"})
                        await handle_game_progress(str(room_id), room, result)

                new_owner = room.remove_player(websocket)
                
                print(f"[断开连接 - 房间{room_id}] 玩家 {player_name} 离开了游戏。")

                await broadcast(str(room_id), {
                    "type": "chat",
                    "sender": "系统",
                    "content": f"👋 {player_name} 离开了房间。"
                })

                if new_owner and new_owner in room.players:
                    new_owner_name = room.players[new_owner]["name"]
                    await broadcast(str(room_id), {
                        "type": "chat",
                        "sender": "系统",
                        "content": f"👑 房主已转移给 {new_owner_name}"
                    })
                    await send_to(new_owner, {
                        "type": "owner_changed",
                        "is_owner": True,
                        "message": "你现在是房主了！"
                    })

                await broadcast_player_list(str(room_id))

            client_rooms.pop(websocket, None)
        connected_clients.discard(websocket)



# ========== HTTP 文件服务器（在子线程中运行） ==========
class MyHTTPHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=os.path.dirname(os.path.abspath(__file__)), **kwargs)

    def do_GET(self):
        if self.path == '/room_info':
            info = {}
            for room_id, room in rooms.items():
                info[room_id] = len(room.join_order)
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(json.dumps(info).encode('utf-8'))
            return
        super().do_GET()

    def log_message(self, format, *args):
        pass  # 静默 HTTP 日志

def start_http_server():
    httpd = http.server.HTTPServer(('0.0.0.0', HTTP_PORT), MyHTTPHandler)
    print(f"[HTTP服务器] 网页访问: http://0.0.0.0:{HTTP_PORT}/index.html")
    httpd.serve_forever()


# ========== 启动 ==========
async def main():
    # 启动 HTTP 服务器（子线程）
    http_thread = threading.Thread(target=start_http_server, daemon=True)
    http_thread.start()

    # 启动 WebSocket 服务器
    print(f"[WebSocket服务器] 正在监听 ws://{WS_HOST}:{WS_PORT}")
    print(f"[德州扑克] 等待玩家加入...")
    print(f"")
    print(f"=== 手机访问方式 ===")
    print(f"1. 确保手机和电脑在同一网络")
    print(f"2. 手机浏览器打开: http://你的电脑IP:{HTTP_PORT}/index.html")
    print(f"====================")

    async with websockets.serve(handle_client, WS_HOST, WS_PORT):
        await asyncio.Future()  # 永远运行

if __name__ == "__main__":
    asyncio.run(main())
