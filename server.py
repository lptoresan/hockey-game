import socket
import time
import math
import select
import argparse

from config import *
from utils import send_json, recv_frames, clamp

class PlayerSession:
    """Represents a player connected to the server."""
    def __init__(self, conn: socket.socket, address, player_id: int):
        self.conn = conn
        self.address = address
        self.player_id = player_id
        self.buffer = bytearray()
        self.input = {"up": False, "down": False}
        self.connected = True

    def fileno(self):
        return self.conn.fileno()

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass
        self.connected = False

    def send(self, obj):
        if self.connected:
            send_json(self.conn, obj)

    def recv_all_msgs(self):
        messages = []
        try:
            chunk = self.conn.recv(4096)
            if not chunk:
                self.connected = False
                return messages
            self.buffer += chunk
            messages = recv_frames(self.buffer)
        except BlockingIOError:
            pass
        except Exception:
            self.connected = False
        return messages

class GameState:
    """Maintains the current game state."""
    def __init__(self):
        self.reset_full()

    def reset_full(self):
        self.left_y = FIELD_HEIGHT // 2 - BAR_HEIGHT // 2
        self.right_y = FIELD_HEIGHT // 2 - BAR_HEIGHT // 2
        self.score_left = 0
        self.score_right = 0
        self.ball_x = FIELD_WIDTH // 2
        self.ball_y = FIELD_HEIGHT // 2
        self.ball_vx = BALL_BASE_SPEED if time.time_ns() % 2 else -BALL_BASE_SPEED
        self.ball_vy = 0.0
        self.game_started_at = None
        self.game_over = False

    def reset_ball(self, to_left: bool):
        self.ball_x = FIELD_WIDTH // 2
        self.ball_y = FIELD_HEIGHT // 2
        self.ball_vx = -BALL_BASE_SPEED if to_left else BALL_BASE_SPEED
        self.ball_vy = 0.0

    def snapshot(self, remaining):
        return {
            "type": "state",
            "ball": {"x": self.ball_x, "y": self.ball_y},
            "p1": {"y": self.left_y},
            "p2": {"y": self.right_y},
            "score": {"p1": self.score_left, "p2": self.score_right},
            "time": max(0, int(remaining)),
            "game_over": self.game_over,
        }

class GameServer:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.server_socket = None
        self.players = []
        self.state = None

    def accept_players(self):
        print("[Server] Waiting for players...")
        while len(self.players) < 2:
            try:
                conn, addr = self.server_socket.accept()
            except socket.timeout:
                continue
            try:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass
            conn.setblocking(False)
            player_id = len(self.players) + 1
            player = PlayerSession(conn, addr, player_id)
            self.players.append(player)
            print(f"[Server] Client connected: {addr} -> player {player_id} (total {len(self.players)}/2)")
            player.send({
                "type": "hello",
                "player": player_id,
                "width": FIELD_WIDTH,
                "height": FIELD_HEIGHT,
                "waiting": len(self.players) < 2
            })

    def broadcast(self, obj):
        for player in self.players:
            try:
                player.send(obj)
            except Exception:
                player.connected = False

    def close_all(self):
        for p in self.players:
            p.close()
        if self.server_socket:
            try:
                self.server_socket.close()
            except Exception:
                pass

    def run(self):
        print(f"[Server] Starting on {self.host}:{self.port}")
        self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_socket.bind((self.host, self.port))
        self.server_socket.listen(2)
        self.server_socket.settimeout(0.5)

        try:
            self.accept_players()
        except KeyboardInterrupt:
            print("[Server] Closed by Ctrl+C.")
            self.close_all()
            return

        self.broadcast({"type": "match_start"})
        print("[Server] Both players connected. Starting game!")

        self.state = GameState()
        self.state.game_started_at = time.monotonic()
        last_time = time.monotonic()

        # Geometry
        GOAL_Y0 = FIELD_HEIGHT // 2 - GOAL_HEIGHT // 2
        GOAL_Y1 = FIELD_HEIGHT // 2 + GOAL_HEIGHT // 2
        LEFT_GOAL_X_FRONT = FIELD_MARGIN + 40
        RIGHT_GOAL_X_FRONT = FIELD_WIDTH - FIELD_MARGIN - 40
        LEFT_GOAL_X_BACK = LEFT_GOAL_X_FRONT - GOAL_WIDTH
        RIGHT_GOAL_X_BACK = RIGHT_GOAL_X_FRONT + GOAL_WIDTH
        POST_T = BALL_DIAMETER / 2 + 1

        running = True
        while running:
            now = time.monotonic()
            dt = now - last_time
            last_time = now

            elapsed = now - self.state.game_started_at
            remaining = GAME_DURATION - elapsed
            if remaining <= 0 and not self.state.game_over:
                self.state.game_over = True

            # --- Receive inputs
            rlist, _, _ = select.select([p.conn for p in self.players if p.connected], [], [], 0)
            for p in self.players:
                if p.connected and p.conn in rlist:
                    messages = p.recv_all_msgs()
                    for msg in messages:
                        if msg.get("type") == "input":
                            keys = msg.get("keys", {})
                            p.input["up"] = bool(keys.get("up", False))
                            p.input["down"] = bool(keys.get("down", False))
                        elif msg.get("type") == "bye":
                            print(f"[Server] Client requested exit: {p.address}")
                            for other_p in self.players:
                                if other_p is not p:
                                    try:
                                        other_p.send({"type": "opponent_left"})
                                    except Exception:
                                        pass
                            running = False
                            break
                if not p.connected:
                    print(f"[Server] Client disconnected: {p.address}")
                    for other_p in self.players:
                        if other_p is not p:
                            try:
                                other_p.send({"type": "opponent_left"})
                            except Exception:
                                pass
                    running = False
                    break

            if not running:
                break

            # --- Update game state
            left, right = self.players[0], self.players[1]
            if not self.state.game_over:
                dy_left = (BAR_SPEED * dt) * (-1 if left.input["up"] else (1 if left.input["down"] else 0))
                dy_right = (BAR_SPEED * dt) * (-1 if right.input["up"] else (1 if right.input["down"] else 0))
                self.state.left_y = clamp(self.state.left_y + dy_left, FIELD_MARGIN, FIELD_HEIGHT - FIELD_MARGIN - BAR_HEIGHT)
                self.state.right_y = clamp(self.state.right_y + dy_right, FIELD_MARGIN, FIELD_HEIGHT - FIELD_MARGIN - BAR_HEIGHT)

                # Ball
                prev_x = self.state.ball_x
                prev_y = self.state.ball_y
                self.state.ball_x += self.state.ball_vx * dt
                self.state.ball_y += self.state.ball_vy * dt

                # Ceil/floor
                top = FIELD_MARGIN - 5
                bottom = FIELD_HEIGHT - FIELD_MARGIN + 5
                if self.state.ball_y - BALL_DIAMETER / 2 < top:
                    self.state.ball_y = top + BALL_DIAMETER / 2
                    self.state.ball_vy *= -1
                elif self.state.ball_y + BALL_DIAMETER / 2 > bottom:
                    self.state.ball_y = bottom - BALL_DIAMETER / 2
                    self.state.ball_vy *= -1

                # Paddles and goals
                def paddle_rect(x_left, y_top):
                    return (x_left, y_top, BAR_WIDTH, BAR_HEIGHT)
                def aabb_overlap(ax, ay, aw, ah, bx, by, bw, bh):
                    return (ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by)
                left_x = FIELD_MARGIN + 100
                right_x = FIELD_WIDTH - FIELD_MARGIN - BAR_WIDTH - 100
                ball_rect = (
                    self.state.ball_x - BALL_DIAMETER / 2,
                    self.state.ball_y - BALL_DIAMETER / 2,
                    BALL_DIAMETER, BALL_DIAMETER
                )
                # Left paddle
                l_rect = paddle_rect(left_x, self.state.left_y)
                if aabb_overlap(*l_rect, *ball_rect):
                    bx, by, bw, bh = ball_rect
                    px, py, pw, ph = l_rect
                    overlap_left = (bx + bw) - px
                    overlap_right = (px + pw) - bx
                    overlap_top = (by + bh) - py
                    overlap_bottom = (py + ph) - by
                    min_ox = min(overlap_left, overlap_right)
                    min_oy = min(overlap_top, overlap_bottom)
                    r = BALL_DIAMETER / 2.0
                    if min_oy < min_ox:
                        if overlap_top < overlap_bottom:
                            self.state.ball_y = py - r - 0.1
                            self.state.ball_vy = -abs(self.state.ball_vy) if abs(self.state.ball_vy) > 1e-6 else -(BALL_BASE_SPEED * 0.6)
                        else:
                            self.state.ball_y = py + ph + r + 0.1
                            self.state.ball_vy = abs(self.state.ball_vy) if abs(self.state.ball_vy) > 1e-6 else (BALL_BASE_SPEED * 0.6)
                        rel = ((self.state.ball_y) - (self.state.left_y + BAR_HEIGHT / 2)) / (BAR_HEIGHT / 2)
                        rel = clamp(rel, -1, 1)
                        self.state.ball_vx = clamp(self.state.ball_vx + rel * (BALL_SPEED_INCREMENT * 0.2), -MAX_BALL_SPEED, MAX_BALL_SPEED)
                    else:
                        if self.state.ball_vx < 0:
                            rel = ((self.state.ball_y) - (self.state.left_y + BAR_HEIGHT / 2)) / (BAR_HEIGHT / 2)
                            rel = clamp(rel, -1, 1)
                            ang = math.radians(MAX_BALL_ANGLE_DEGREES) * rel
                            speed = min(math.hypot(self.state.ball_vx, self.state.ball_vy) + BALL_SPEED_INCREMENT, MAX_BALL_SPEED)
                            self.state.ball_vx = speed * math.cos(ang)
                            self.state.ball_vy = speed * math.sin(ang)
                            self.state.ball_x = left_x + BAR_WIDTH + r + 1
                        else:
                            rel = ((self.state.ball_y) - (self.state.left_y + BAR_HEIGHT / 2)) / (BAR_HEIGHT / 2)
                            rel = clamp(rel, -1, 1)
                            ang = math.radians(MAX_BALL_ANGLE_DEGREES) * rel
                            speed = min(math.hypot(self.state.ball_vx, self.state.ball_vy) + BALL_SPEED_INCREMENT, MAX_BALL_SPEED)
                            self.state.ball_vx = -speed * math.cos(ang)
                            self.state.ball_vy = speed * math.sin(ang)
                            self.state.ball_x = left_x - r - 1
                # Right paddle
                ball_rect = (
                    self.state.ball_x - BALL_DIAMETER / 2,
                    self.state.ball_y - BALL_DIAMETER / 2,
                    BALL_DIAMETER, BALL_DIAMETER
                )
                r_rect = paddle_rect(right_x, self.state.right_y)
                if aabb_overlap(*r_rect, *ball_rect):
                    bx, by, bw, bh = ball_rect
                    px, py, pw, ph = r_rect
                    overlap_left = (bx + bw) - px
                    overlap_right = (px + pw) - bx
                    overlap_top = (by + bh) - py
                    overlap_bottom = (py + ph) - by
                    min_ox = min(overlap_left, overlap_right)
                    min_oy = min(overlap_top, overlap_bottom)
                    r = BALL_DIAMETER / 2.0
                    if min_oy < min_ox:
                        if overlap_top < overlap_bottom:
                            self.state.ball_y = py - r - 0.1
                            self.state.ball_vy = -abs(self.state.ball_vy) if abs(self.state.ball_vy) > 1e-6 else -(BALL_BASE_SPEED * 0.6)
                        else:
                            self.state.ball_y = py + ph + r + 0.1
                            self.state.ball_vy = abs(self.state.ball_vy) if abs(self.state.ball_vy) > 1e-6 else (BALL_BASE_SPEED * 0.6)
                        rel = ((self.state.ball_y) - (self.state.right_y + BAR_HEIGHT / 2)) / (BAR_HEIGHT / 2)
                        rel = clamp(rel, -1, 1)
                        self.state.ball_vx = clamp(self.state.ball_vx + rel * (BALL_SPEED_INCREMENT * 0.2), -MAX_BALL_SPEED, MAX_BALL_SPEED)
                    else:
                        if self.state.ball_vx > 0:
                            rel = ((self.state.ball_y) - (self.state.right_y + BAR_HEIGHT / 2)) / (BAR_HEIGHT / 2)
                            rel = clamp(rel, -1, 1)
                            ang = math.radians(MAX_BALL_ANGLE_DEGREES) * rel
                            speed = min(math.hypot(self.state.ball_vx, self.state.ball_vy) + BALL_SPEED_INCREMENT, MAX_BALL_SPEED)
                            self.state.ball_vx = -speed * math.cos(ang)
                            self.state.ball_vy = speed * math.sin(ang)
                            self.state.ball_x = right_x - r - 1
                        else:
                            rel = ((self.state.ball_y) - (self.state.right_y + BAR_HEIGHT / 2)) / (BAR_HEIGHT / 2)
                            rel = clamp(rel, -1, 1)
                            ang = math.radians(MAX_BALL_ANGLE_DEGREES) * rel
                            speed = min(math.hypot(self.state.ball_vx, self.state.ball_vy) + BALL_SPEED_INCREMENT, MAX_BALL_SPEED)
                            self.state.ball_vx = speed * math.cos(ang)
                            self.state.ball_vy = speed * math.sin(ang)
                            self.state.ball_x = right_x + pw + r + 1

                # Goals and rebounds
                r = BALL_DIAMETER / 2
                bx_left_prev = prev_x - r
                bx_right_prev = prev_x + r
                bx_left_cur = self.state.ball_x - r
                bx_right_cur = self.state.ball_x + r
                by_prev_top = prev_y - r
                by_cur_top = self.state.ball_y - r
                by_prev_bot = prev_y + r
                by_cur_bot = self.state.ball_y + r

                scored = False

                if self.state.ball_vx < 0 and bx_left_prev > LEFT_GOAL_X_FRONT and bx_left_cur <= LEFT_GOAL_X_FRONT:
                    denom = (bx_left_prev - bx_left_cur) or 1e-9
                    t = (bx_left_prev - LEFT_GOAL_X_FRONT) / denom
                    y_cross = prev_y + t * (self.state.ball_y - prev_y)
                    if GOAL_Y0 <= y_cross <= GOAL_Y1:
                        self.state.score_right += 1
                        self.state.reset_ball(to_left=False)
                        scored = True
                elif self.state.ball_vx > 0 and bx_right_prev < RIGHT_GOAL_X_FRONT and bx_right_cur >= RIGHT_GOAL_X_FRONT:
                    denom = (bx_right_cur - bx_right_prev) or 1e-9
                    t = (RIGHT_GOAL_X_FRONT - bx_right_prev) / denom
                    y_cross = prev_y + t * (self.state.ball_y - prev_y)
                    if GOAL_Y0 <= y_cross <= GOAL_Y1:
                        self.state.score_left += 1
                        self.state.reset_ball(to_left=True)
                        scored = True

                if not scored:
                    if bx_left_cur <= LEFT_GOAL_X_BACK - 30:
                        self.state.ball_vx = abs(self.state.ball_vx)
                        self.state.ball_x = LEFT_GOAL_X_BACK - 30 + r + 0.1
                    if bx_right_cur >= RIGHT_GOAL_X_BACK + 30:
                        self.state.ball_vx = -abs(self.state.ball_vx)
                        self.state.ball_x = RIGHT_GOAL_X_BACK + 30 - r - 0.1

                    if self.state.ball_vx > 0 and bx_left_prev < LEFT_GOAL_X_FRONT and bx_left_cur >= LEFT_GOAL_X_FRONT:
                        denom = (bx_left_cur - bx_left_prev) or 1e-9
                        t = (LEFT_GOAL_X_FRONT - bx_left_prev) / denom
                        y_cross = prev_y + t * (self.state.ball_y - prev_y)
                        if GOAL_Y0 <= y_cross <= GOAL_Y1:
                            self.state.ball_vx = -abs(self.state.ball_vx)
                            self.state.ball_x = LEFT_GOAL_X_FRONT - r - 0.1
                    if self.state.ball_vx < 0 and bx_right_prev > RIGHT_GOAL_X_FRONT and bx_right_cur <= RIGHT_GOAL_X_FRONT:
                        denom = (bx_right_prev - bx_right_cur) or 1e-9
                        t = (bx_right_prev - RIGHT_GOAL_X_FRONT) / denom
                        y_cross = prev_y + t * (self.state.ball_y - prev_y)
                        if GOAL_Y0 <= y_cross <= GOAL_Y1:
                            self.state.ball_vx = abs(self.state.ball_vx)
                            self.state.ball_x = RIGHT_GOAL_X_FRONT + r + 0.1

                    # Rebound on face
                    left_front_band_prev = (LEFT_GOAL_X_FRONT - POST_T) <= prev_x <= (LEFT_GOAL_X_FRONT + POST_T)
                    left_front_band_cur = (LEFT_GOAL_X_FRONT - POST_T) <= self.state.ball_x <= (LEFT_GOAL_X_FRONT + POST_T)
                    right_front_band_prev = (RIGHT_GOAL_X_FRONT - POST_T) <= prev_x <= (RIGHT_GOAL_X_FRONT + POST_T)
                    right_front_band_cur = (RIGHT_GOAL_X_FRONT - POST_T) <= self.state.ball_x <= (RIGHT_GOAL_X_FRONT + POST_T)
                    near_any_front = (left_front_band_prev or left_front_band_cur or right_front_band_prev or right_front_band_cur)
                    if near_any_front:
                        if self.state.ball_vy < 0 and by_prev_top > GOAL_Y0 and by_cur_top <= GOAL_Y0:
                            self.state.ball_y = GOAL_Y0 + r + 0.1
                            self.state.ball_vy = abs(self.state.ball_vy)
                        elif self.state.ball_vy > 0 and by_prev_bot < GOAL_Y1 and by_cur_bot >= GOAL_Y1:
                            self.state.ball_y = GOAL_Y1 - r - 0.1
                            self.state.ball_vy = -abs(self.state.ball_vy)

            snap = self.state.snapshot(remaining if not self.state.game_over else 0)
            self.broadcast(snap)

            if self.state.game_over or not running:
                time.sleep(7.0)
                break

            frame_budget = 1.0 / FRAMES_PER_SECOND
            spent = time.monotonic() - now
            if spent < frame_budget:
                time.sleep(frame_budget - spent)

        print("[Server] Closing all connections.")
        self.close_all()

def main():
    parser = argparse.ArgumentParser(description="Table Hockey - Server")
    parser.add_argument("--host", default="0.0.0.0", help="Server address to listen on (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"TCP port (default: {DEFAULT_PORT})")
    args = parser.parse_args()
    server = GameServer(args.host, args.port)
    server.run()

if __name__ == "__main__":
    main()