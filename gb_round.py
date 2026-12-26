# Copyright (c) 2026 qiumaimai
# Licensed under the MIT License. See the LICENSE file.

from decimal import Decimal, ROUND_HALF_EVEN
import math
from typing import Union


def gb_round(value: Union[float, int, Decimal], ndigits: int = 0) -> Union[float, int]:
    if value is None or math.isnan(value) or math.isinf(value):
        return value

    if ndigits < 0:

        factor = 10 ** (-ndigits)
        return int(gb_round(value / factor, 0)) * factor

    if ndigits == 0:

        int_part = int(math.floor(value)) if value >= 0 else int(math.ceil(value))
        frac_part = abs(value - int_part)
        return _gb_round_to_int(value)



    factor = 10 ** ndigits
    scaled = value * factor
    rounded_scaled = _gb_round_to_int(scaled)
    result = rounded_scaled / factor

    return result


def _gb_round_to_int(value: float) -> int:
    if value >= 0:
        sign = 1
    else:
        sign = -1
        value = -value


    d = Decimal(str(value))
    int_part = int(d.to_integral_value(rounding='ROUND_FLOOR'))              
    frac_str = str(d - int_part).lstrip('0').lstrip('.')

    if not frac_str or frac_str == '0':
        return sign * int_part


    first_digit = int(frac_str[0])

    if first_digit < 5:

        return sign * int_part
    elif first_digit > 5:

        return sign * (int_part + 1)
    else:


        has_nonzero_after = False
        for ch in frac_str[1:]:
            if ch != '0':
                has_nonzero_after = True
                break

        if has_nonzero_after:

            return sign * (int_part + 1)
        else:

            if int_part % 2 == 0:

                return sign * int_part
            else:

                return sign * (int_part + 1)



if __name__ == '__main__':
    test_cases = [

        (2.501, 1, 2.6),               
        (2.500, 1, 2.5),              
        (1.500, 1, 1.6),                                            



        (2.500, 0, 2),                             
        (1.500, 0, 2),                             
        (3.499, 1, 3.5),             
        (3.601, 1, 3.6),             
        (2.5001, 1, 2.6),              
        (1.250, 1, 1.3),                                                             


        (1.250, 1, 1.2),               
        (1.350, 1, 1.4),                             
        (-2.501, 1, -2.6),                       
        (-2.500, 1, -2.5),               
        (-1.500, 1, -1.6),                         







        (-1.500, 0, -2),         
        (0.0, 0, 0),
        (123.456, 2, 123.46),              
        (123.454, 2, 123.45),              
        (0.285, 2, 0.29),                                 








    ]


    test_cases = [
        (2.501, 1, 2.6),                 
        (2.500, 1, 2.5),                                   






        (2.51, 1, 2.6),                                           





                              







        




        




        



        

        





        



        



        




        




        




        

        


        


        









        



        





        




    ]

    test_cases = [

        (3.499, 1, 3.5),               
        (3.601, 1, 3.6),               
        (123.456, 2, 123.46),          
        

        (1.25, 1, 1.2),                  
        (1.35, 1, 1.4),                     
        (2.5, 0, 2),                     
        (1.5, 0, 2),                        
        

        (1.250, 1, 1.2),                 
        (1.350, 1, 1.4),                    
        

        (1.251, 1, 1.3),                  
        (2.51, 0, 3),                     
        (2.55, 1, 2.6),                         
        (2.551, 1, 2.6),                              
        

        (-1.25, 1, -1.2),
        (-1.35, 1, -1.4),
        (-1.251, 1, -1.3),
        (-1.5, 0, -2),
        

        (0.0, 0, 0),
        

        (1.0, 0, 1),
        (1.0, 1, 1.0),
        (0.285, 2, 0.28),                       
        (0.2850001, 2, 0.29),                      
    ]

    all_passed = True
    for val, nd, expected in test_cases:
        result = gb_round(val, nd)
        status = "PASS" if result == expected else "FAIL"
        if status == "":
            all_passed = False
        print(f"{status} gb_round({val}, {nd}) = {result} (expected {expected})")

    if all_passed:
        print("\n所有测试通过！")
    else:
        print("\n存在失败测试！")
