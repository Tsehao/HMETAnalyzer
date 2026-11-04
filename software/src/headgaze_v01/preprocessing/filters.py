class LowPassFilter:
    def __init__(self, alpha, initval=0.0):
        self.y = self.s = initval
        self.a = alpha
        self.initialized = False

    def set_alpha(self, alpha):
        if not (0.0 < alpha <= 1.0):
            raise Exception("alpha should be in (0.0, 1.0]")
        self.a = alpha

    def filter(self, value):
        if self.initialized:
            result = self.a * value + (1.0 - self.a) * self.s
        else:
            result = value
            self.initialized = True
        self.y = value
        self.s = result
        return result

    def filter_with_alpha(self, value, alpha):
        self.set_alpha(alpha)
        return self.filter(value)

    def has_last_raw_value(self):
        return self.initialized

    def last_raw_value(self):
        return self.y


class OneEuroFilter:
    def __init__(self, freq, min_cutoff=1.0, beta_=0.007, d_cutoff=1.0):
        self.freq = freq
        self.min_cutoff = min_cutoff
        self.beta = beta_
        self.d_cutoff = d_cutoff
        self.x = LowPassFilter(self.alpha(min_cutoff))
        self.dx = LowPassFilter(self.alpha(d_cutoff))
        self.last_time = -1

    def alpha(self, cutoff):
        te = 1.0 / self.freq
        tau = 1.0 / (6.2831855 * cutoff)
        return 1.0 / (1.0 + tau / te)

    def filter(self, value, timestamp=-1):
        self.last_time = timestamp
        d_value = (value - self.x.last_raw_value()) * self.freq if self.x.has_last_raw_value() else 0.0
        ed_value = self.dx.filter_with_alpha(d_value, self.alpha(self.d_cutoff))
        cutoff = self.min_cutoff + self.beta * abs(ed_value)
        return self.x.filter_with_alpha(value, self.alpha(cutoff))

    def filter_values(self, values, timestamp=-1):
        if len(values) == 1:
            return self.filter(values[0], timestamp)
        return [self.filter(val, timestamp) for val in values]


class HeuristicFilter:
    def __init__(self, look_ahead):
        self.raw_x = []
        self.raw_y = []
        self.dummy_x = -1024
        self.dummy_y = -1024
        self.look_ahead = look_ahead

    def filter_values(self, values, timestamp=-1):
        if len(values) != 2:
            raise ValueError("Heuristic filter requires two values")
        self.raw_x = self.do_filter(True, values[0])
        self.raw_y = self.do_filter(False, values[1])
        if len(self.raw_x) == self.look_ahead * 2:
            if self.dummy_x == -1024 and self.dummy_y == -1024:
                return values
            else:
                return [self.dummy_x, self.dummy_y]
        else:
            return values

    def do_filter(self, is_x, element):
        raw = self.raw_x if is_x else self.raw_y
        raw.append(element)
        if len(raw) == self.look_ahead * 2 + 1:
            for next_val in range(1, self.look_ahead + 1):
                condition_one = (
                        raw[self.look_ahead - next_val] < raw[self.look_ahead] and
                        raw[self.look_ahead] > raw[self.look_ahead + next_val]
                )
                condition_two = (
                        raw[self.look_ahead - next_val] > raw[self.look_ahead] and
                        raw[self.look_ahead] < raw[self.look_ahead + next_val]
                )
                if condition_one or condition_two:
                    prev_dist = abs(raw[self.look_ahead - next_val] - raw[self.look_ahead])
                    next_dist = abs(raw[self.look_ahead + next_val] - raw[self.look_ahead])
                    if prev_dist < next_dist:
                        raw[self.look_ahead] = raw[self.look_ahead - next_val]
                    else:
                        raw[self.look_ahead] = raw[self.look_ahead + next_val]
            if is_x:
                self.dummy_x = raw[self.look_ahead]
            else:
                self.dummy_y = raw[self.look_ahead]
            raw.pop(0)
        return raw
